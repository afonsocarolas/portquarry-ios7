"""Start the original iOS 6 QuartzCore renderer inside a UI guest."""
import hashlib
import struct

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0

from guest_fast_paths import install_fast_paths
from guest_input import SYSTEM_APP_EVENT_SERVICE
from guest_patterns import install_pattern_tiling
from guest_system_sounds import install_system_sounds
from macho import PAGE

IOS6_CACHE_SHA256 = '8f673493487f9964e0327cea51756c04e2780a7ee3616c09448d46dc04abdf74'
RENDER_SERVICE = b'com.apple.CARenderServer'
WORKSPACE_SERVICE = b'PurpleWorkspacePort'
DISPLAY_SERVICE = b'com.apple.backboard.display.services'
HID_SERVICE = b'com.apple.backboard.hid.services'


def verify_ios6_cache(cache_path, feature):
    digest = hashlib.sha256()
    with cache_path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != IOS6_CACHE_SHA256:
        raise ValueError(f'{feature} requires the original iPhone3,1 10A403 ARMv7 cache')


def prepare_ios6_renderer(runtime, cache_path, entry):
    verify_ios6_cache(cache_path, 'the iOS 6 renderer')
    runtime.bootstrap_services.setdefault(RENDER_SERVICE, 0)
    runtime.bootstrap_services.setdefault(SYSTEM_APP_EVENT_SERVICE, 0)
    if runtime.process_name == b'SpringBoard':
        runtime.backboard_display_port = runtime.allocate_port()
        runtime.bootstrap_services[DISPLAY_SERVICE] = runtime.backboard_display_port
    runtime.backboard_hid_port = runtime.allocate_port()
    runtime.bootstrap_services[HID_SERVICE] = runtime.backboard_hid_port
    if WORKSPACE_SERVICE not in runtime.bootstrap_services:
        runtime.bootstrap_services[WORKSPACE_SERVICE] = runtime.allocate_receive_right()

    # Thumb trampoline to the pinned QuartzCore and Objective-C cache addresses.
    # CARenderServerStart(); CARenderServerRegister(NULL); [CAWindowServer server];
    instructions = (
        0x4b05, 0x4798,                 # ldr r3, start; blx r3
        0x2000, 0x4b05, 0x4798,         # movs r0, #0; ldr r3, register; blx r3
        0x4805, 0x4905, 0x4b06, 0x4798, # ldr r0, class; ldr r1, selector; ldr r3, send; blx r3
    )
    addresses = (0x3149d835, 0x3149d841, 0x397a1520, 0x35201d04, 0x351face4)
    code = struct.pack('<12H5I', *instructions, 0xbf00, 0xbf00, 0xbf00, *addresses)
    cpu = runtime.cpu
    stub = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
    cpu.mem_write(stub, code)
    cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
    if cache_path is not None:
        install_pattern_tiling(runtime, cache_path)
        install_system_sounds(runtime, cache_path)
    started = False
    main_context = None

    def start(cpu, address, size, data):
        nonlocal started, main_context
        if started:
            return
        if runtime.cache_base != 0x30000000:
            raise ValueError('the iOS 6 QuartzCore cache is unavailable at its expected address')
        install_fast_paths(runtime)
        started = True
        main_context = cpu.context_save()
        cpu.reg_write(UC_ARM_REG_PC, stub | 1)
        runtime.thread.yielded = True
        cpu.emu_stop()

    def resume(cpu, address, size, data):
        nonlocal main_context
        if main_context is None:
            return
        if not cpu.reg_read(UC_ARM_REG_R0) or not runtime.bootstrap_services[RENDER_SERVICE]:
            raise ValueError('iOS 6 QuartzCore did not start its window server')
        runtime.log('started the original iOS 6 QuartzCore window server')
        cpu.context_restore(main_context)
        main_context = None
        cpu.reg_write(UC_ARM_REG_PC, entry)
        runtime.thread.yielded = True
        cpu.emu_stop()

    main_address = entry & ~1
    return_address = stub + len(instructions) * 2
    # Unicorn's Python binding releases the native callback immediately on removal.
    # Keep these one-shot callbacks registered until the engine is torn down.
    cpu.hook_add(UC_HOOK_CODE, start, begin=main_address, end=main_address)
    cpu.hook_add(UC_HOOK_CODE, resume, begin=return_address, end=return_address)
