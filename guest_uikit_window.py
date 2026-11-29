"""Capture original iOS 6 windows through their UIKit layers."""
import hashlib
import os
import struct
import time

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE, UcError
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R5, UC_ARM_REG_R7

from guest_calls import GuestCalls
from guest_camera import GuestCamera
from guest_input import SYSTEM_APP_EVENT_SERVICE
from guest_photo_privacy import CAMERA_PROCESS, PHOTOS_EXECUTABLES, PHOTOS_PROCESS
from guest_settings_snapshot import install_settings_snapshot
from guest_symbols import CacheSymbols
from macho import PAGE


WINDOW_EXECUTABLES = {
    PHOTOS_PROCESS: ('Photos', PHOTOS_EXECUTABLES[PHOTOS_PROCESS]),
    b'/Applications/Preferences.app/Preferences\0': (
        'Settings', '099154cdbc65d7b7f590400fe451ae5652bb5fd036329351e87d9d0370156e06'),
    b'/Applications/MobileSafari.app/MobileSafari\0': (
        'Safari', 'a9ed8a460a8c388c1a1dbb6cc14b7fe985b25adb3d633a18ad552feca162af16'),
    b'/System/Library/CoreServices/SpringBoard.app/SpringBoard\0': (
        'SpringBoard', '2d4681440248d5f916e0c95ce8c517921f22c54b75c2d6c0ea9d9a1d0c1f4a8e'),
}
CACHE_PATH = '/System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'
MAKE_KEY_AND_VISIBLE = 0x34e2a194
INSTALL_RETURN = 0x2e
OBSERVER_ENTRY = 0x48
BITMAP_READY = 0xb2
PHOTOS_BITMAP_READY = OBSERVER_ENTRY + 0x76


def thumb_stub(callback, *, visible_windows=False):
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
    install = struct.pack('<24H6I', *install, *install_addresses)
    if visible_windows:
        return install + visible_windows_observer()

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
    return install + struct.pack('<58H19I', *observer, *observer_addresses)


def visible_windows_observer():
    # Thumb observer for the same cache. UIKit supplies the actual back-to-front
    # window order, including the alert and the keyboard's UITextEffectsWindow.
    instructions = (
        # Require an application and key window before capturing the screen.
        0xb5f0, 0xb083, 0x481e, 0x491f, 0x4c1f, 0x47a0, 0xb3b0, 0x491f, 0x4c1f, 0x47a0, 0xb390,
        # [UIWindow allWindowsIncludingInternalWindows:YES onlyVisibleWindows:YES], then count.
        0x481f, 0x491f, 0x2201, 0x2301, 0x4c1f, 0x47a0, 0x4604, 0xb354, 0x4b1e, 0x4798, 0x4605, 0xb335,
        # UIGraphicsBeginImageContextWithOptions({320, 480}, false, 2); get its CGContext.
        0x481d, 0x491d, 0x2200, 0xf04f, 0x4380, 0x4f1c, 0x47b8, 0x4f1c, 0x47b8, 0x4606, 0xb1ce, 0x2700,
        # Visit each window once, rendering its existing CALayer into the same context.
        0x4620, 0x4639, 0x4b1a, 0x4798, 0xb138, 0x4919, 0x4b1a, 0x4798, 0xb118, 0x4919, 0x4632, 0x4b19, 0x4798,
        0x3701, 0x42af, 0xd3ef,
        # Expose bitmap data and stride at the host hook, then close the context.
        0x4630, 0x4b17, 0x4798, 0x4605, 0x4630, 0x4b16, 0x4798, 0x4607, 0xbf00,
        0x4b15, 0x4798, 0xb003, 0xbdf0,
    )
    addresses = (
        0x39ee570c, 0x35202431, 0x34d8e605,    # UIApplication sharedApplication
        0x352020ea, 0x34e363e5,                # UIApplication keyWindow
        0x39ee589c, 0x352016c0, 0x34d9e285,    # UIWindow allWindowsIncludingInternalWindows:onlyVisibleWindows:
        0x351fa164,                           # CFArrayGetCount
        0x43a00000, 0x43f00000,                # logical width and height
        0x34db4319, 0x34d96e39,                # UIGraphicsBeginImageContextWithOptions / UIGraphicsGetCurrentContext
        0x351fa184,                           # CFArrayGetValueAtIndex
        0x3520471d, 0x34d90c25,                # UIView layer
        0x3520dfc4, 0x314415e9,                # CALayer renderInContext:
        0x32ccc1c1, 0x32ccc201,                # CGBitmapContextGetData / CGBitmapContextGetBytesPerRow
        0x34db46c5,                           # UIGraphicsEndImageContext
    )
    return struct.pack('<64H21I', *instructions, *addresses)


def install_uikit_window_capture(runtime, executable):
    # Called only after the original iPhone3,1 10A403 QuartzCore cache check.
    profile = WINDOW_EXECUTABLES.get(runtime.process_path)
    if os.environ.get('PQ_NO_WINDOW_CAPTURE'):
        return
    if profile is None:
        # Any other UIKit app: the window server shows it, and the capture below only steps in
        # for what the server leaves out. Games draw through OpenGL ES and need neither.
        if runtime.host_gles1 or runtime.stop_on_frame or os.environ.get('PQ_NO_WINDOW_SERVER_FRAMES'):
            return
        profile = (runtime.process_name.decode(errors='replace'), None)
    label, digest = profile
    generic = digest is None
    springboard = label == 'SpringBoard'
    # Settings and Photos need completed control transitions even on closely spaced touches.
    frame_interval = {'SpringBoard': 0.8, 'Safari': 1.8}.get(label, 0.0)
    if springboard and (not runtime.configured or runtime.stop_on_frame):
        return
    if not generic and hashlib.sha256(executable.read_bytes()).hexdigest() != digest:
        return
    if springboard and runtime.workspace_frame_directory is not None:
        install_settings_snapshot(runtime, runtime.workspace_frame_directory)
    # Settings and apps without a profile of their own are drawn by the original window server
    # whenever that shows all of them: the compositor repaints only what changed, where a
    # capture rasterizes whole windows. It shows the application's main window and the status
    # bar; an alert or the keyboard lives in a window of its own, and while one is up the
    # capture takes over.
    composited = ((label == 'Settings' or generic) and not runtime.stop_on_frame and runtime.display is not None
                  and not os.environ.get('PQ_NO_WINDOW_SERVER_FRAMES'))
    # SpringBoard first presents the original boot logo through its display IOSurface.
    runtime.uikit_window_presents_frames = not springboard and not composited
    cpu = runtime.cpu
    stub = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
    callback = stub + OBSERVER_ENTRY
    # Every visible window is captured, back to front, where a keyboard or an alert may be among them.
    visible_windows = label == 'Photos' or composited
    cpu.mem_write(stub, thumb_stub(callback | 1, visible_windows=visible_windows))
    cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
    started = False
    original_context = None
    installed_at = MAKE_KEY_AND_VISIBLE | 1
    last_frame = float('-inf')
    photos_application = None

    def install(cpu, address, size, data):
        nonlocal started, original_context, installed_at
        if started:
            return
        started = True
        installed_at = address | 1
        original_context = cpu.context_save()
        cpu.reg_write(UC_ARM_REG_PC, stub | 1)
        runtime.thread.yielded = True
        cpu.emu_stop()

    def resume(cpu, address, size, data):
        nonlocal original_context
        if original_context is None:
            return
        if not cpu.reg_read(UC_ARM_REG_R5):
            runtime.uikit_window_presents_frames = False
        elif not springboard:
            runtime.uikit_frame_pending = True
        cpu.context_restore(original_context)
        original_context = None
        cpu.reg_write(UC_ARM_REG_PC, installed_at)
        runtime.thread.yielded = True
        cpu.emu_stop()

    calls = GuestCalls(runtime) if composited else None
    if composited and runtime.process_path == CAMERA_PROCESS:
        GuestCamera(runtime)
    names = {}
    deciding, decided = set(), set()
    server_frames = composited

    def count_windows(scratch):
        send = functions['send']
        if not names:
            for name in (b'allWindowsIncludingInternalWindows:onlyVisibleWindows:', b'count', b'objectAtIndex:',
                         b'isKindOfClass:', b'isOnScreen'):
                cpu.mem_write(scratch, name + b'\0')
                names[name] = yield (functions['sel'], scratch)
            for name in (b'UIWindow', b'UITextEffectsWindow', b'UIKeyboard'):
                cpu.mem_write(scratch, name + b'\0')
                names[name] = yield (functions['class'], scratch)
        windows = yield (send, names[b'UIWindow'], names[b'allWindowsIncludingInternalWindows:onlyVisibleWindows:'], 1, 1)
        count = (yield (send, windows, names[b'count'])) if windows else 0
        # The keyboard's window stays visible after the keyboard has gone; it only counts while that is up.
        keyboard = (yield (send, names[b'UIKeyboard'], names[b'isOnScreen'])) & 0xff if names[b'UIKeyboard'] else 0
        others = 0
        for index in range(min(count, 8)):
            window = yield (send, windows, names[b'objectAtIndex:'], index)
            others += not (yield (send, window, names[b'isKindOfClass:'], names[b'UITextEffectsWindow'])) & 0xff
        visible[0] = others + 2 * bool(keyboard) if count <= 8 else count
        if runtime.idle_sequence is not None:
            # Work that another part of the host wants done on the app's main thread.
            yield from runtime.idle_sequence(cpu, scratch, functions)
        if [count, others, keyboard] != visible[1:]:
            visible[1:] = count, others, keyboard
            runtime.log(f'{label} has {count} visible windows, {others} besides the keyboard\'s; keyboard up: {bool(keyboard)}')

    def choose_source(cpu):
        nonlocal server_frames
        thread = runtime.thread.tid
        deciding.discard(thread)
        use_server = 1 <= visible[0] <= 2
        if use_server != server_frames:
            server_frames = use_server
            runtime.uikit_window_presents_frames = not use_server
            # Rare and worth seeing in a session log without tracing.
            print(f'[display] {label} is shown by {"the window server" if use_server else "window capture"}', flush=True)
            if use_server:
                runtime.show_display_surface()
            else:
                runtime.uikit_frame_pending = True
        if use_server:
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
        else:
            # What changes in a window the server does not show never reaches the display,
            # so nothing announces it: capture whenever the run loop has run.
            runtime.uikit_frame_pending = True
            decided.add(thread)

    visible = [0, None, None, None]
    functions = {}
    if composited:
        symbols = CacheSymbols(runtime.guest_path(CACHE_PATH))
        try:
            functions = {'send': symbols.address('libobjc.A.dylib', '_objc_msgSend'),
                         'sel': symbols.address('libobjc.A.dylib', '_sel_registerName'),
                         'class': symbols.address('libobjc.A.dylib', '_objc_getClass'),
                         'main': symbols.address('UIKit', '_UIApplicationMain') & ~1}
        finally:
            symbols.close()

    def throttle(cpu, address, size, data):
        nonlocal last_frame
        if composited:
            thread = runtime.thread.tid
            if thread in decided:
                decided.discard(thread)
            elif thread not in deciding:
                deciding.add(thread)
                calls.start(count_windows, choose_source)
                return
        now = time.monotonic()
        if visible_windows and photos_application:
            try:
                flags, = struct.unpack('<I', cpu.mem_read(photos_application + 0x58, 4))
            except UcError:
                flags = 0
            if (flags >> 17) & 0xf:
                # UIKit can have a visible Albums frame while its alert window
                # still blocks interaction. Present only the completed state.
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
                return
        if springboard or visible_windows:
            event_name = runtime.bootstrap_services.get(SYSTEM_APP_EVENT_SERVICE)
            event_port = runtime.receive_rights.get(event_name)
            if event_port is not None and event_port.messages:
                # Let UIKit handle its queued touches before another window-stack rasterization.
                cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
                return
        if now < last_frame + frame_interval or (not springboard and not runtime.uikit_frame_pending):
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
        else:
            runtime.uikit_frame_pending = False
            last_frame = now

    def capture(cpu, address, size, data):
        nonlocal last_frame
        width, height = runtime.display.width, runtime.display.height
        pixels, stride = cpu.reg_read(UC_ARM_REG_R5), cpu.reg_read(UC_ARM_REG_R7)
        if pixels and stride == width * 4:
            painted = runtime.frame.capture_bgra(pixels, width, height, stride, cpu.mem_read)
            # Give the native main run loop time to dispatch events between full rasterizations.
            if springboard:
                last_frame = time.monotonic()
            if painted:
                runtime.uikit_window_presents_frames = True
                runtime.log(f'display submitted {label} window layers to {runtime.frame.path}')
                if runtime.stop_on_frame:
                    runtime.reached_frame = True
                    cpu.emu_stop()

    # Keep the native callbacks alive for the Unicorn engine's lifetime.
    cpu.hook_add(UC_HOOK_CODE, install, begin=MAKE_KEY_AND_VISIBLE, end=MAKE_KEY_AND_VISIBLE)
    if generic and 'main' in functions:
        # An app whose window comes out of a nib never calls makeKeyAndVisible itself.
        cpu.hook_add(UC_HOOK_CODE, install, begin=functions['main'], end=functions['main'])
    cpu.hook_add(UC_HOOK_CODE, resume, begin=stub + INSTALL_RETURN, end=stub + INSTALL_RETURN)
    cpu.hook_add(UC_HOOK_CODE, throttle, begin=callback, end=callback)
    if label == 'Settings':
        # The stock Wi-Fi pane inserts scan rows without submitting a display
        # surface. Capture its finished UIKit table on the next run-loop idle.
        def wifi_rows_updated(cpu, address, size, data):
            runtime.uikit_frame_pending = True
        cpu.hook_add(UC_HOOK_CODE, wifi_rows_updated, begin=0x3745e1d0, end=0x3745e1d0)
    bitmap_ready = stub + (PHOTOS_BITMAP_READY if visible_windows else BITMAP_READY)
    cpu.hook_add(UC_HOOK_CODE, capture, begin=bitmap_ready, end=bitmap_ready)
    if label == 'Photos':
        def identify_application(cpu, address, size, data):
            nonlocal photos_application
            photos_application = cpu.reg_read(UC_ARM_REG_R0)
        cpu.hook_add(UC_HOOK_CODE, identify_application, begin=0x34e04220, end=0x34e04220)
