"""Supply the original Settings framebuffer to SpringBoard's ZoomDown view."""
import struct

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_SP

from display_frame import read_bgra_frame
from guest_surfaces import BGRA
from macho import PAGE


ZOOM_DOWN_VIEW_CALL = 0x189a2a
ZOOM_DOWN_VIEW_RETURN = 0x189a2e
SNAPSHOT_SURFACE_RETURN = 0x18e53a
IOSURFACE_LOOKUP = 0x356a65dd


def install_settings_snapshot(runtime, frame_directory):
    """Install only for the verified iPhone3,1 10A403 SpringBoard and cache."""
    cpu = runtime.cpu
    stub = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
    cpu.mem_write(stub, b'\x00\xbf')  # Thumb NOP at the IOSurfaceLookup return address.
    cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
    zoom_thread = None
    original_context = None
    surface = None

    def start_view(_cpu, _address, _size, _data):
        nonlocal zoom_thread
        zoom_thread = runtime.thread.tid

    def finish_view(_cpu, _address, _size, _data):
        nonlocal zoom_thread
        if zoom_thread == runtime.thread.tid:
            zoom_thread = None

    def use_snapshot(cpu, _address, _size, _data):
        nonlocal original_context, surface
        if zoom_thread != runtime.thread.tid or original_context is not None:
            return
        pid = runtime.workspace.take_home_snapshot()
        if pid is None or cpu.reg_read(UC_ARM_REG_R0):
            return
        # The child renders its own UIKit windows. The SpringBoard process lacks the
        # original remote CAContext, so its snapshot factory returned a null IOSurface.
        width, height = runtime.display.width, runtime.display.height
        try:
            # A host that keeps every guest in one process hands the frame over directly.
            direct = getattr(frame_directory, 'read_frame', None)
            pixels = (direct(pid, width, height) if direct is not None
                      else read_bgra_frame(frame_directory / f'{pid}.png', width, height))
            if surface is None:
                surface = runtime.surfaces.create(width, height, width * 4, 4, BGRA)
            cpu.mem_write(surface.address, pixels)
        except (OSError, ValueError) as error:
            runtime.log(f'Settings snapshot unavailable: {error}')
            return
        # The landscape-independent portrait framebuffer uses an identity transform.
        cpu.mem_write(cpu.reg_read(UC_ARM_REG_SP) + 0x30, struct.pack('<6f', 1, 0, 0, 1, 0, 0))
        original_context = cpu.context_save()
        cpu.reg_write(UC_ARM_REG_R0, surface.identifier)
        cpu.reg_write(UC_ARM_REG_LR, stub | 1)
        cpu.reg_write(UC_ARM_REG_PC, IOSURFACE_LOOKUP)
        runtime.thread.yielded = True
        cpu.emu_stop()

    def resume_factory(cpu, _address, _size, _data):
        nonlocal original_context
        snapshot = cpu.reg_read(UC_ARM_REG_R0)
        cpu.context_restore(original_context)
        original_context = None
        # Continue the native SBFullscreenZoomView factory with the retained IOSurface.
        cpu.reg_write(UC_ARM_REG_R0, snapshot)
        cpu.reg_write(UC_ARM_REG_PC, SNAPSHOT_SURFACE_RETURN | 1)
        runtime.thread.yielded = True
        cpu.emu_stop()
        if snapshot:
            runtime.log('provided the original Settings framebuffer to the native Home animation')

    cpu.hook_add(UC_HOOK_CODE, start_view, begin=ZOOM_DOWN_VIEW_CALL, end=ZOOM_DOWN_VIEW_CALL)
    cpu.hook_add(UC_HOOK_CODE, finish_view, begin=ZOOM_DOWN_VIEW_RETURN, end=ZOOM_DOWN_VIEW_RETURN)
    cpu.hook_add(UC_HOOK_CODE, use_snapshot, begin=SNAPSHOT_SURFACE_RETURN, end=SNAPSHOT_SURFACE_RETURN)
    cpu.hook_add(UC_HOOK_CODE, resume_factory, begin=stub, end=stub)
