"""Give the original Camera app a picture.

On a real device the viewfinder is fed by the media server. Here the host supplies the
frames: on the app's own main thread the guest is told that its preview has started, which
opens the iris, and a layer under its controls shows an IOSurface that the host fills.
"""
import math
import os
import struct
import time

import guest_clock
import zlib

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0

from display_frame import PNG_SIGNATURE, png_chunk
from guest_calls import GuestCalls, float_bits
from guest_surfaces import BGRA
from guest_symbols import CacheSymbols
from macho import PAGE

WIDTH, HEIGHT = 480, 640          # the frame the host supplies, portrait
PREVIEW = (0.0, 0.0, 320.0, 427.0)  # where the app shows its viewfinder, in points
INTERVAL = 0.1                    # seconds between looks at the host's camera


def test_pattern(width, height, moment):
    """Moving colour bars, for hosts without a camera."""
    shift = int(moment * 60) % width
    row = bytearray(width * 4)
    for x in range(width):
        band = ((x + shift) * 8 // width) % 8
        row[4 * x:4 * x + 4] = bytes((255 * (band & 1), 255 * (band >> 1 & 1), 255 * (band >> 2 & 1), 255))
    return bytes(row) * height


def png(pixels, width, height):
    """BGRA rows as a PNG file."""
    rows = bytearray((1 + width * 3) * height)
    for y in range(height):
        source = pixels[y * width * 4:(y + 1) * width * 4]
        start = y * (1 + width * 3) + 1
        rows[start:start + 3 * width:3] = source[2::4]
        rows[start + 1:start + 3 * width:3] = source[1::4]
        rows[start + 2:start + 3 * width:3] = source[0::4]
    header = png_chunk(b'IHDR', struct.pack('>2I5B', width, height, 8, 2, 0, 0, 0))
    return PNG_SIGNATURE + header + png_chunk(b'IDAT', zlib.compress(bytes(rows), 3)) + png_chunk(b'IEND', b'')


class GuestCamera:
    def __init__(self, runtime, source=None):
        self.runtime = runtime
        # `source()` returns WIDTH × HEIGHT BGRA rows from the top, or None when there is no new frame.
        host = source or getattr(runtime, 'camera_source', None)
        self.has_host_camera = host is not None
        self.source = host or (lambda: test_pattern(WIDTH, HEIGHT, guest_clock.monotonic()))
        self.started = guest_clock.monotonic()
        self.selectors, self.classes = {}, {}
        self.timer = self.layer = self.surface = None
        self.failed = False
        symbols = CacheSymbols(runtime.guest_path('/System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'))
        try:
            self.functions = {
                'timer': symbols.address('CoreFoundation', '_CFRunLoopTimerCreate'),
                'add_timer': symbols.address('CoreFoundation', '_CFRunLoopAddTimer'),
                'main_loop': symbols.address('CoreFoundation', '_CFRunLoopGetMain'),
                'common_modes': symbols.address('CoreFoundation', '_kCFRunLoopCommonModes'),
                'surface': symbols.address('IOSurface', '_IOSurfaceLookup'),
                'implementation': symbols.address('libobjc.A.dylib', '_class_getMethodImplementation'),
                'save': symbols.address('UIKit', '_UIImageWriteToSavedPhotosAlbum'),
                'jpeg': symbols.address('UIKit', '_UIImageJPEGRepresentation'),
            }
        finally:
            symbols.close()
        # What the wake-up timer calls: a function that returns at once.
        self.callout = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
        runtime.cpu.mem_write(self.callout, struct.pack('<H', 0x4770))  # bx lr
        runtime.cpu.mem_protect(self.callout, PAGE, UC_PROT_READ | UC_PROT_EXEC)
        # Room for the file of one photograph, which the guest reads when the shutter is pressed.
        self.photo = runtime.map_anonymous(4 * 1024 * 1024, UC_PROT_READ | UC_PROT_WRITE)
        self.calls = GuestCalls(runtime)
        self.latest = None
        self.controller = self.view = 0
        self.taken = 0
        runtime.idle_sequence = self.idle

    # Helpers for sequences of guest calls; each is used with `yield from`.

    def selector(self, tools, name):
        cpu, scratch, functions = tools
        if name not in self.selectors:
            cpu.mem_write(scratch, name + b'\0')
            self.selectors[name] = yield (functions['sel'], scratch)
        return self.selectors[name]

    def lookup(self, tools, name):
        cpu, scratch, functions = tools
        if name not in self.classes:
            cpu.mem_write(scratch, name + b'\0')
            self.classes[name] = yield (functions['class'], scratch)
        return self.classes[name]

    def message(self, tools, receiver, name, *arguments):
        selector = yield from self.selector(tools, name)
        return (yield (tools[2]['send'], receiver, selector, *arguments))

    def idle(self, cpu, scratch, functions):
        tools = (cpu, scratch, functions)
        self.send_functions = functions
        if self.failed:
            return
        if self.timer is None:
            # Nothing else wakes an idle app often enough to show moving pictures.
            interval = struct.unpack('<2I', struct.pack('<d', INTERVAL))
            # iOS on ARMv7 passes a double in the next two argument words, without aligning it.
            self.timer = yield (self.functions['timer'], 0, 0, 0, *interval, 0, 0, self.callout | 1, 0)
            loop = yield (self.functions['main_loop'],)
            modes, = struct.unpack('<I', cpu.mem_read(self.functions['common_modes'] & ~1, 4))
            yield (self.functions['add_timer'], loop, self.timer, modes)
        if self.layer is None:
            if guest_clock.monotonic() < self.started + 2:
                return
            yield from self.open(tools)
        if self.layer:
            pixels = self.source()
            if pixels is not None and len(pixels) == WIDTH * HEIGHT * 4:
                self.latest = pixels
                cpu.mem_write(self.surface.address, pixels)
                yield from self.message(tools, self.layer, b'setContentsChanged')

    def open(self, tools):
        cpu = tools[0]
        controller_class = yield from self.lookup(tools, b'PLCameraController')
        controller = yield from self.message(tools, controller_class, b'sharedInstance')
        view = (yield from self.message(tools, controller, b'delegate')) if controller else 0
        if not view:
            self.failed = True
            print('[camera] the app has no camera view', flush=True)
            return
        self.surface = self.runtime.surfaces.create(WIDTH, HEIGHT, WIDTH * 4, 4, BGRA)
        # Black until the host's camera delivers; the moving bars are for hosts without one.
        cpu.mem_write(self.surface.address, bytes(WIDTH * HEIGHT * 4) if self.has_host_camera
                      else test_pattern(WIDTH, HEIGHT, 0))
        reference = yield (self.functions['surface'], self.surface.identifier)
        layers = yield from self.lookup(tools, b'CALayer')
        layer = yield from self.message(tools, layers, b'layer')
        yield from self.message(tools, layer, b'setFrame:', *(float_bits(value) for value in PREVIEW))
        yield from self.message(tools, layer, b'setContents:', reference)
        parent = yield from self.message(tools, view, b'layer')
        yield from self.message(tools, parent, b'insertSublayer:atIndex:', layer, 1)  # above the app's black backdrop, below its controls
        self.layer = layer
        self.controller, self.view = controller, view
        # Without the media server the controller is never ready and has nothing to capture with.
        for name, hook in ((b'isReady', self.yes), (b'canCapturePhoto', self.yes), (b'capturePhoto', self.capture)):
            selector = yield from self.selector(tools, name)
            address = (yield (self.functions['implementation'], controller_class, selector)) & ~1
            cpu.hook_add(UC_HOOK_CODE, hook, begin=address, end=address)
        # The app's own answer to a started preview: it opens the iris.
        yield from self.message(tools, view, b'cameraControllerPreviewDidStart:', controller)
        print(f'[camera] viewfinder layer installed and the iris asked to open', flush=True)

    @staticmethod
    def yes(cpu, _address, _size, _data):
        cpu.reg_write(UC_ARM_REG_R0, 1)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def capture(self, cpu, _address, _size, _data):
        """In place of -[PLCameraController capturePhoto]: save what the viewfinder shows."""
        pixels = self.latest or (bytes(WIDTH * HEIGHT * 4) if self.has_host_camera
                                 else test_pattern(WIDTH, HEIGHT, guest_clock.monotonic()))
        file = png(pixels, WIDTH, HEIGHT)
        cpu.mem_write(self.photo, file)

        def sequence(scratch):
            tools = (cpu, scratch, self.send_functions)
            data_class = yield from self.lookup(tools, b'NSData')
            data = yield from self.message(tools, data_class, b'dataWithBytes:length:', self.photo, len(file))
            images = yield from self.lookup(tools, b'UIImage')
            image = yield from self.message(tools, images, b'imageWithData:', data)
            if image:
                # The library expects what a camera delivers: a JPEG. The guest encodes it itself.
                encoded = yield (self.functions['jpeg'], image, float_bits(0.9))
                image = (yield from self.message(tools, images, b'imageWithData:', encoded)) if encoded else 0
            if image:
                yield (self.functions['save'], image, 0, 0, 0)
                self.taken += 1
            print(f'[camera] photograph {self.taken} handed to the photo library ({len(file)} bytes)', flush=True)

        def finish(cpu):
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

        self.calls.start(sequence, finish)
