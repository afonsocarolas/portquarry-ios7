"""Exercise the native renderer's one-shot trampolines without loading firmware."""

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R2, UC_ARM_REG_R5

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator
from guest_photo_privacy import PHOTOS_PROCESS
from guest_render import RENDER_SERVICE, prepare_ios6_renderer
from guest_uikit_window import INSTALL_RETURN, MAKE_KEY_AND_VISIBLE, WINDOW_EXECUTABLES, install_uikit_window_capture
from macho import PAGE


def check_one_shot(runtime, entry, stub, return_offset, success_register):
    cpu = runtime.cpu
    resume = stub + return_offset
    cpu.mem_map(entry & -PAGE, PAGE)
    cpu.mem_write(entry, b'\xa5\x22')  # Thumb movs r2, #0xa5
    cpu.mem_write(resume, b'\x00\xbf')  # Thumb nop for checking a repeated resume address.

    def step(address):
        runtime.thread.yielded = False
        cpu.emu_start(address | 1, address + 2, count=1)

    def reject_self_removal(handle):
        raise AssertionError(f'hook {handle} unregistered while Unicorn was executing it')

    with patch.object(cpu, 'hook_del', reject_self_removal):
        cpu.reg_write(UC_ARM_REG_R2, 0x19)
        step(entry)
        assert runtime.thread.yielded and cpu.reg_read(UC_ARM_REG_PC) == stub

        cpu.reg_write(success_register, 1)
        cpu.reg_write(UC_ARM_REG_R2, 0x2a)
        step(resume)
        assert runtime.thread.yielded and cpu.reg_read(UC_ARM_REG_PC) == entry
        assert cpu.reg_read(UC_ARM_REG_R2) == 0x19

        step(entry)
        assert not runtime.thread.yielded and cpu.reg_read(UC_ARM_REG_R2) == 0xa5
        cpu.reg_write(success_register, 0)
        step(resume)
        assert not runtime.thread.yielded and cpu.reg_read(UC_ARM_REG_PC) == resume + 2


runtime = Emulator()
runtime.cache_base = 0x30000000
stub = runtime.next_mapping
entry = 0x10000
with patch('guest_render.verify_ios6_cache'):
    prepare_ios6_renderer(runtime, None, entry | 1)
runtime.bootstrap_services[RENDER_SERVICE] = runtime.allocate_receive_right()
check_one_shot(runtime, entry, stub, 0x12, UC_ARM_REG_R0)

runtime = Emulator()
runtime.process_path = PHOTOS_PROCESS
stub = runtime.next_mapping
image_data = b'UIKit observer test executable'
executable = SimpleNamespace(read_bytes=lambda: image_data)
with patch.dict(WINDOW_EXECUTABLES, {PHOTOS_PROCESS: ('Photos', hashlib.sha256(image_data).hexdigest())}):
    install_uikit_window_capture(runtime, executable)
check_one_shot(runtime, MAKE_KEY_AND_VISIBLE, stub, INSTALL_RETURN, UC_ARM_REG_R5)
assert runtime.uikit_window_presents_frames and runtime.uikit_frame_pending

print('PASS: QuartzCore and UIKit one-shot hooks preserve callback ownership and resume native execution once')
