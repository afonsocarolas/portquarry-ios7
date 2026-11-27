"""Capture the original Safari window through its iOS 6 UIKit layers."""
import hashlib
import struct
import time

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R5, UC_ARM_REG_R7

from macho import PAGE


SAFARI_SHA256 = 'a9ed8a460a8c388c1a1dbb6cc14b7fe985b25adb3d633a18ad552feca162af16'
MAKE_KEY_AND_VISIBLE = 0x34e2a194
INSTALL_RETURN = 0x2e
OBSERVER_ENTRY = 0x48
BITMAP_READY = 0xb2
FRAME_INTERVAL = 0.8


def thumb_stub(callback):
    install = (
        # CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, 0, callback, NULL).
        0xb082, 0x4c0b, 0x9400, 0x2000, 0x9001, 0x2120, 0x2201, 0x2300,
        0x4c08, 0x47a0, 0x4605, 0xb14d,
        # CFRunLoopAddObserver(CFRunLoopGetMain(), observer, kCFRunLoopCommonModes).
        0x4c07, 0x47a0, 0x4629, 0x4a08, 0x6812, 0x4c06, 0x47a0,
        # Release the observer's local reference and yield back to UIKit.
        0x4628, 0x4c06, 0x47a0, 0xb002, 0xbe01,
    )
    install_addresses = (
        callback, 0x321a1bd1, 0x321a7abd, 0x321a1cad, 0x3997f3a4, 0x321962ad,
    )
    observer = (
        # Get the application's current key window and its original CALayer.
        0xb5f0, 0xb081, 0x481b, 0x491c, 0x4c1c, 0x47a0, 0x4604, 0xb37c,
        0x491b, 0x4d1c, 0x47a8, 0xb358, 0x491d, 0x4d1e, 0x47a8, 0x4605, 0xb335,
        # UIGraphicsBeginImageContextWithOptions({320, 480}, false, 2); get its CGContext.
        0x481d, 0x491d, 0x2200, 0x4b1d, 0x4f1e, 0x47b8, 0x4f1e, 0x47b8, 0x4606, 0xb1d6,
        # Render the key window and, when present, the actual status bar window into the same context.
        0x4628, 0x491d, 0x4632, 0x4f1d, 0x47b8,
        0x4620, 0x4911, 0x4f11, 0x47b8, 0xb138, 0x4911, 0x4f11, 0x47b8, 0xb118,
        0x4917, 0x4632, 0x4f17, 0x47b8,
        # Get bitmap data and row stride, expose them at the host hook, and end the context.
        0x4630, 0x4f16, 0x47b8, 0x4605, 0x4630, 0x4f15, 0x47b8, 0x4607, 0xbf00,
        0x4f0f, 0x47b8, 0xb001, 0xbdf0,
    )
    observer_addresses = (
        0x39ee570c, 0x35202431, 0x34d8e605,   # UIApplication, sharedApplication selector and method
        0x352020ea, 0x34e363e5,               # keyWindow
        0x35204de4, 0x34f5c61d,               # statusBarWindow
        0x3520471d, 0x34d90c25,               # UIView layer
        0x43a00000, 0x43f00000, 0x40000000,   # logical width, height and backing scale
        0x34db4319, 0x34d96e39, 0x34db46c5,   # UIGraphicsBegin/GetCurrent/EndImageContext
        0x3520dfc4, 0x314415e9,               # CALayer renderInContext:
        0x32ccc1c1, 0x32ccc201,               # CGBitmapContextGetData / GetBytesPerRow
    )
    return (struct.pack('<24H6I', *install, *install_addresses)
            + struct.pack('<58H19I', *observer, *observer_addresses))


def install_safari_window_capture(runtime, executable):
    # Called only after the original iPhone3,1 10A403 QuartzCore cache check.
    if (runtime.process_path != b'/Applications/MobileSafari.app/MobileSafari\0'
            or hashlib.sha256(executable.read_bytes()).hexdigest() != SAFARI_SHA256):
        return False
    cpu = runtime.cpu
    stub = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
    callback = stub + OBSERVER_ENTRY
    cpu.mem_write(stub, thumb_stub(callback | 1))
    cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
    original_context = None
    last_frame = float('-inf')

    def install(cpu, address, size, data):
        nonlocal original_context
        cpu.hook_del(activation)
        original_context = cpu.context_save()
        cpu.reg_write(UC_ARM_REG_PC, stub | 1)
        runtime.thread.yielded = True
        cpu.emu_stop()

    def resume(cpu, address, size, data):
        nonlocal original_context
        cpu.hook_del(installed)
        if not cpu.reg_read(UC_ARM_REG_R5):
            runtime.safari_window_capture = False
        cpu.context_restore(original_context)
        original_context = None
        cpu.reg_write(UC_ARM_REG_PC, MAKE_KEY_AND_VISIBLE | 1)
        runtime.thread.yielded = True
        cpu.emu_stop()

    def throttle(cpu, address, size, data):
        nonlocal last_frame
        now = time.monotonic()
        if now < last_frame + FRAME_INTERVAL:
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
        else:
            last_frame = now

    def capture(cpu, address, size, data):
        width, height = runtime.display.width, runtime.display.height
        pixels, stride = cpu.reg_read(UC_ARM_REG_R5), cpu.reg_read(UC_ARM_REG_R7)
        if pixels and stride == width * 4:
            painted = runtime.frame.capture_bgra(pixels, width, height, stride, cpu.mem_read)
            if painted:
                runtime.log(f'display submitted Safari window layers to {runtime.frame.path}')
                if runtime.stop_on_frame:
                    runtime.reached_frame = True
                    cpu.emu_stop()

    activation = cpu.hook_add(UC_HOOK_CODE, install, begin=MAKE_KEY_AND_VISIBLE, end=MAKE_KEY_AND_VISIBLE)
    installed = cpu.hook_add(UC_HOOK_CODE, resume, begin=stub + INSTALL_RETURN, end=stub + INSTALL_RETURN)
    cpu.hook_add(UC_HOOK_CODE, throttle, begin=callback, end=callback)
    cpu.hook_add(UC_HOOK_CODE, capture, begin=stub + BITMAP_READY, end=stub + BITMAP_READY)
    return True
