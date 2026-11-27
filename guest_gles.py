"""Translate a subset of the iOS 6 GLES 1 fixed-function API to macOS CGL."""

import ctypes as ct
import hashlib
import struct
from dataclasses import dataclass, field

from unicorn import UC_HOOK_CODE, UC_PROT_READ, UC_PROT_WRITE, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_R3, UC_ARM_REG_SP,
)

from guest_surfaces import BGRA
from guest_render import IOS6_CACHE_SHA256
from macho import PAGE


GL_FRAMEBUFFER, GL_RENDERBUFFER = 0x8d40, 0x8d41
GL_FRAMEBUFFER_COMPLETE, GL_RGBA8 = 0x8cd5, 0x8058
GL_INVALID_ENUM, GL_INVALID_VALUE, GL_INVALID_OPERATION = 0x0500, 0x0501, 0x0502
GL_PACK_ALIGNMENT, GL_UNPACK_ALIGNMENT = 0x0d05, 0x0cf5
GL_TEXTURE_2D, GL_RGBA, GL_BGRA, GL_UNSIGNED_BYTE = 0x0de1, 0x1908, 0x80e1, 0x1401
MAX_DIMENSION = 2048
MAX_TRANSFER = 16 * 1024 * 1024
ARM_ARGUMENTS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
NATIVE = object()

# Entry points in the original iPhone3,1 10A403 ARMv7 shared cache.
# The caller verifies its SHA-256 before installing any of these hooks.
UINT, INT, FLOAT, DOUBLE, POINTER = ct.c_uint, ct.c_int, ct.c_float, ct.c_double, ct.c_void_p
DIRECT_CALLS = (
    ((0x36a62158, 0x36a62660), 'glBindFramebufferEXT', (UINT, UINT), None),
    ((0x36a62094, 0x36a6259c), 'glBindRenderbufferEXT', (UINT, UINT), None),
    ((0x36a6222c, 0x36a626d0), 'glFramebufferRenderbufferEXT', (UINT, UINT, UINT, UINT), None),
    ((0x36a621ac, 0x36a626b4), 'glCheckFramebufferStatusEXT', (UINT,), UINT),
    ((0x36a60044,), 'glBindTexture', (UINT, UINT), None),
    ((0x36a60060,), 'glBlendFunc', (UINT, UINT), None),
    ((0x36a6007c,), 'glClear', (UINT,), None),
    ((0x36a603c0,), 'glDisable', (UINT,), None),
    ((0x36a60444,), 'glEnable', (UINT,), None),
    ((0x36a60a50,), 'glLoadIdentity', (), None),
    ((0x36a60b44,), 'glMatrixMode', (UINT,), None),
    ((0x36a60d3c,), 'glPopMatrix', (), None),
    ((0x36a60d54,), 'glPushMatrix', (), None),
    ((0x36a610a8,), 'glTexParameteri', (UINT, UINT, INT), None),
    ((0x36a611fc,), 'glViewport', (INT, INT, INT, INT), None),
)
FLOAT_CALLS = (
    (0x36a60094, 'glClearColor', 4, FLOAT),
    (0x36a60c10, 'glOrtho', 6, DOUBLE),
    (0x36a60da8, 'glRotatef', 4, FLOAT),
    (0x36a61178, 'glTranslatef', 3, FLOAT),
)
OBJECT_CALLS = (
    ((0x36a62190, 0x36a62698), 'glGenFramebuffersEXT', True),
    ((0x36a620cc, 0x36a625d4), 'glGenRenderbuffersEXT', True),
    ((0x36a605d0,), 'glGenTextures', True),
    ((0x36a6267c,), 'glDeleteFramebuffersEXT', False),
    ((0x36a625b8,), 'glDeleteRenderbuffersEXT', False),
    ((0x36a60328,), 'glDeleteTextures', False),
)
ARRAY_CALLS = (
    (0x36a60268, 0x8076, 'glColorPointer'),
    (0x36a60f1c, 0x8078, 'glTexCoordPointer'),
    (0x36a611d0, 0x8074, 'glVertexPointer'),
)
GL_INTEGER_COUNTS = {
    0x0ba2: 4,  # GL_VIEWPORT
    0x0d05: 1,  # GL_PACK_ALIGNMENT
    0x0cf5: 1,  # GL_UNPACK_ALIGNMENT
    0x0d33: 1,  # GL_MAX_TEXTURE_SIZE
    0x0d3a: 2,  # GL_MAX_VIEWPORT_DIMS
    0x8069: 1,  # GL_TEXTURE_BINDING_2D
    0x84e2: 1,  # GL_ACTIVE_TEXTURE
    0x8ca6: 1,  # GL_FRAMEBUFFER_BINDING
    0x8ca7: 1,  # GL_RENDERBUFFER_BINDING
}
GL_STRINGS = {
    0x1f00: b'PortQuarry',
    0x1f01: b'macOS CGL',
    0x1f02: b'OpenGL ES-CM 1.1 (PortQuarry fixed-function subset)',
    0x1f03: b'GL_OES_framebuffer_object',
}
ARRAY_FORMATS = {
    0x8074: (range(2, 5), {0x1402: 2, 0x1406: 4}),  # vertex
    0x8076: (range(3, 5), {0x1400: 1, 0x1401: 1, 0x1402: 2, 0x1406: 4}),  # color
    0x8078: (range(1, 5), {0x1402: 2, 0x1406: 4}),  # texture coordinates
}


def verify_gles_cache(cache_path):
    digest = hashlib.sha256()
    with cache_path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != IOS6_CACHE_SHA256:
        raise ValueError('host GLES 1 requires the original iPhone3,1 10A403 ARMv7 cache')


@dataclass
class Context:
    handle: POINTER
    pack: int = 4
    unpack: int = 4
    error: int = 0
    arrays: dict = field(default_factory=dict)
    enabled_arrays: set = field(default_factory=set)
    drawable_size: tuple[int, int] | None = None


class GuestGLES1:
    def __init__(self, runtime):
        self.runtime = runtime
        self.cpu = runtime.cpu
        self.gl = ct.CDLL('/System/Library/Frameworks/OpenGL.framework/OpenGL')
        self.contexts = {}
        self.current = {}
        self.host_current = None
        self.strings = {}
        self.surface = None
        self.active_frame_count = 0
        self.install_hooks()

    def bind(self, name, arguments, result=None):
        function = getattr(self.gl, name)
        function.argtypes = arguments
        function.restype = result
        return function

    def install_hooks(self):
        self.bind('CGLChoosePixelFormat', (ct.POINTER(INT), ct.POINTER(POINTER), ct.POINTER(INT)), INT)
        self.bind('CGLCreateContext', (POINTER, POINTER, ct.POINTER(POINTER)), INT)
        self.bind('CGLDestroyPixelFormat', (POINTER,), INT)
        self.bind('CGLDestroyContext', (POINTER,), INT)
        self.bind('CGLSetCurrentContext', (POINTER,), INT)
        self.bind('glGetError', (), UINT)
        self.bind('glGetIntegerv', (UINT, ct.POINTER(INT)))
        self.bind('glGetRenderbufferParameterivEXT', (UINT, UINT, ct.POINTER(INT)))
        self.bind('glRenderbufferStorageEXT', (UINT, UINT, INT, INT))
        self.bind('glEnableClientState', (UINT,))
        self.bind('glDisableClientState', (UINT,))
        self.bind('glDrawArrays', (UINT, INT, INT))
        self.bind('glTexImage2D', (UINT, INT, INT, INT, INT, INT, UINT, UINT, POINTER))
        self.bind('glTexParameterf', (UINT, UINT, FLOAT))
        self.bind('glPixelStorei', (UINT, INT))
        self.bind('glReadPixels', (INT, INT, INT, INT, UINT, UINT, POINTER))

        for addresses, name, arguments, result in DIRECT_CALLS:
            function = self.bind(name, arguments, result)
            for address in addresses:
                self.gl_hook(address, len(arguments), function)
        for address, name, count, data_type in FLOAT_CALLS:
            function = self.bind(name, (data_type,) * count)
            self.gl_hook(address, count, lambda *words, fn=function: fn(*self.floats(words)))
        for addresses, name, create in OBJECT_CALLS:
            function = self.bind(name, (INT, ct.POINTER(UINT)))
            for address in addresses:
                self.gl_hook(address, 2, lambda count, ptr, fn=function, new=create: self.objects(fn, new, count, ptr))
        for address, kind, name in ARRAY_CALLS:
            function = self.bind(name, (INT, UINT, INT, POINTER))
            self.gl_hook(address, 4, lambda *words, fn=function, k=kind: self.array_pointer(k, fn, words))
        for address, count, function in (
            (0x36a6074c, 1, self.get_string),
            (0x36a60640, 0, self.get_error),
            (0x36a60694, 2, self.get_integer),
            (0x36a6261c, 3, self.get_renderbuffer_parameter),
            (0x36a620e8, 4, self.renderbuffer_storage),
            (0x36a625f0, 4, self.renderbuffer_storage),
            (0x36a603dc, 1, lambda kind: self.enable_array(kind, False)),
            (0x36a60460, 1, lambda kind: self.enable_array(kind, True)),
            (0x36a603f8, 3, self.draw_arrays),
            (0x36a61010, 9, self.upload_texture),
            (0x36a61060, 3, self.texture_parameter),
            (0x36a60ca0, 2, self.pixel_store),
            (0x36a60d6c, 7, self.read_pixels),
        ):
            self.gl_hook(address, count, function)
        for address, count, function in (
            (0x36a63234, 3, self.initialize),  # -[EAGLContext initWithAPI:]
            (0x36a632f4, 4, self.initialize),  # -[EAGLContext initWithAPI:sharegroup:]
            (0x36a63ac8, 3, self.set_current),
            (0x36a63b68, 0, self.current_object),
            (0x36a63b7c, 1, self.get_api),
            (0x36a639b4, 1, self.deallocate),
            (0x36a63ba4, 4, self.store_drawable),
            (0x36a63d8c, 3, self.present),
        ):
            self.hook(address, count, function)

    def hook(self, address, count, function):
        def call(cpu, address, size, unused):
            words = [cpu.reg_read(reg) for reg in ARM_ARGUMENTS[:count]]
            if count > 4:
                stack = cpu.mem_read(cpu.reg_read(UC_ARM_REG_SP), (count - 4) * 4)
                words.extend(struct.unpack(f'<{count - 4}I', stack))
            result = function(*words)
            if result is NATIVE:
                return
            cpu.reg_write(UC_ARM_REG_R0, result or 0)
            cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))
            self.runtime.thread.yielded = True
            cpu.emu_stop()

        self.cpu.hook_add(UC_HOOK_CODE, call, begin=address, end=address)

    def gl_hook(self, address, count, function):
        def call(*words):
            context = self.contexts.get(self.current_object())
            if context is None:
                return NATIVE
            if not self.make_host_current(context):
                return self.reject(GL_INVALID_OPERATION)
            try:
                return function(*words)
            except UcError:
                return self.reject(GL_INVALID_OPERATION)

        self.hook(address, count, call)

    def initialize(self, context, selector, api, sharegroup=0):
        if api != 1 or sharegroup:
            return NATIVE
        if context in self.contexts:
            return context
        if not context or len(self.contexts) >= 8:
            return 0
        pixel_format = POINTER()
        count = INT()
        attributes = (INT * 3)(99, 0x1000, 0)  # kCGLPFAOpenGLProfile, kCGLOGLPVersion_Legacy
        if self.gl.CGLChoosePixelFormat(attributes, ct.byref(pixel_format), ct.byref(count)) or not pixel_format:
            return 0
        handle = POINTER()
        try:
            if self.gl.CGLCreateContext(pixel_format, None, ct.byref(handle)) or not handle:
                return 0
        finally:
            self.gl.CGLDestroyPixelFormat(pixel_format)
        self.contexts[context] = Context(handle)
        self.runtime.log('created a host CGL context for original EAGL GLES 1')
        return context

    def make_host_current(self, context):
        handle = context.handle if context else None
        if handle != self.host_current:
            if self.gl.CGLSetCurrentContext(handle):
                return False
            self.host_current = handle
        return True

    def set_current(self, cls, selector, context):
        translated = self.contexts.get(context)
        if context and translated is None:
            self.current.pop(self.runtime.thread.tid, None)
            self.make_host_current(None)
            return NATIVE
        if not self.make_host_current(translated):
            return 0
        self.current[self.runtime.thread.tid] = context
        return 1

    def current_object(self):
        return self.current.get(self.runtime.thread.tid, 0)

    def get_api(self, context):
        return 1 if context in self.contexts else NATIVE

    def deallocate(self, context):
        translation = self.contexts.pop(context, None)
        if translation is not None:
            self.current = {tid: current for tid, current in self.current.items() if current != context}
            if self.host_current == translation.handle:
                self.make_host_current(None)
            self.gl.CGLDestroyContext(translation.handle)
        # The object's uninitialised native graphics ivar is NULL. The original
        # dealloc path still releases the Objective-C storage and superclass.
        return NATIVE

    def close(self):
        self.make_host_current(None)
        for context in self.contexts.values():
            self.gl.CGLDestroyContext(context.handle)
        self.contexts.clear()

    @staticmethod
    def floats(words):
        return struct.unpack(f'<{len(words)}f', struct.pack(f'<{len(words)}I', *words))

    def reject(self, error):
        context = self.contexts[self.current_object()]
        if not context.error:
            context.error = error
        return 0

    def get_error(self):
        context = self.contexts[self.current_object()]
        error, context.error = context.error, 0
        return error or self.gl.glGetError()

    def get_string(self, name):
        if name not in GL_STRINGS:
            return self.reject(GL_INVALID_ENUM)
        if name not in self.strings:
            data = GL_STRINGS[name] + b'\0'
            address = self.runtime.map_anonymous(len(data), UC_PROT_READ | UC_PROT_WRITE)
            self.cpu.mem_write(address, data)
            self.cpu.mem_protect(address, PAGE, UC_PROT_READ)
            self.strings[name] = address
        return self.strings[name]

    def get_integer(self, token, output):
        count = GL_INTEGER_COUNTS.get(token)
        if not count:
            return self.reject(GL_INVALID_ENUM)
        values = (INT * count)()
        self.gl.glGetIntegerv(token, values)
        self.cpu.mem_write(output, bytes(values))

    def get_renderbuffer_parameter(self, target, token, output):
        value = INT()
        self.gl.glGetRenderbufferParameterivEXT(target, token, ct.byref(value))
        self.cpu.mem_write(output, struct.pack('<i', value.value))

    def objects(self, function, create, count, address):
        if count > 4096 or (count and not address):
            return self.reject(GL_INVALID_VALUE)
        if count:
            values = (UINT * count)()
            if not create:
                values = (UINT * count).from_buffer_copy(self.cpu.mem_read(address, 4 * count))
            function(count, values)
            if create:
                self.cpu.mem_write(address, bytes(values))

    def renderbuffer_storage(self, target, format, width, height):
        if width > MAX_DIMENSION or height > MAX_DIMENSION:
            return self.reject(GL_INVALID_VALUE)
        self.gl.glRenderbufferStorageEXT(target, format, width, height)

    def array_pointer(self, kind, function, args):
        size, data_type, stride, address = args
        sizes, types = ARRAY_FORMATS[kind]
        units = types.get(data_type)
        if units is None:
            return self.reject(GL_INVALID_ENUM)
        if size not in sizes or stride > 4096:
            return self.reject(GL_INVALID_VALUE)
        self.contexts[self.current_object()].arrays[kind] = (function, size, data_type, stride, address, units)

    def enable_array(self, kind, enabled):
        if kind not in ARRAY_FORMATS:
            return self.reject(GL_INVALID_ENUM)
        active = self.contexts[self.current_object()].enabled_arrays
        if enabled:
            active.add(kind)
            self.gl.glEnableClientState(kind)
        else:
            active.discard(kind)
            self.gl.glDisableClientState(kind)

    def draw_arrays(self, mode, first, count):
        if first > 32768 or count > 32768:
            return self.reject(GL_INVALID_VALUE)
        if not count:
            return
        context = self.contexts[self.current_object()]
        buffers = []
        for kind in context.enabled_arrays:
            array = context.arrays.get(kind)
            if not array:
                return self.reject(GL_INVALID_OPERATION)
            function, size, data_type, stride, address, units = array
            element_size = units * size
            step = stride or element_size
            length = (count - 1) * step + element_size
            if length > MAX_TRANSFER or not address:
                return self.reject(GL_INVALID_VALUE)
            data = bytes(self.cpu.mem_read(address + first * step, length))
            buffers.append((function, size, data_type, stride, ct.create_string_buffer(data)))
        # CGL reads the copied client arrays during this call. A guest address
        # is never passed to the host as a pointer.
        for function, size, data_type, stride, buffer in buffers:
            function(size, data_type, stride, buffer)
        self.gl.glDrawArrays(mode, 0, count)

    def texture_parameter(self, target, name, bits):
        self.gl.glTexParameterf(target, name, self.floats((bits,))[0])

    def pixel_store(self, token, value):
        if token not in (GL_PACK_ALIGNMENT, GL_UNPACK_ALIGNMENT):
            return self.reject(GL_INVALID_ENUM)
        if value not in (1, 2, 4, 8):
            return self.reject(GL_INVALID_VALUE)
        context = self.contexts[self.current_object()]
        if token == GL_PACK_ALIGNMENT:
            context.pack = value
        else:
            context.unpack = value
        self.gl.glPixelStorei(token, value)

    @staticmethod
    def transfer_length(width, height, element_size, alignment):
        row = width * element_size
        stride = (row + alignment - 1) & -alignment
        return (height - 1) * stride + row if width and height else 0

    def upload_texture(self, target, level, internal, width, height, border, format, data_type, address):
        channels = {0x1906: 1, 0x1907: 3, GL_RGBA: 4, 0x1909: 1, 0x190a: 2}
        packed = {(0x1907, 0x8363), (GL_RGBA, 0x8033), (GL_RGBA, 0x8034)}
        element = channels.get(format) if data_type == GL_UNSIGNED_BYTE else 2 if (format, data_type) in packed else 0
        if target != GL_TEXTURE_2D or not element:
            return self.reject(GL_INVALID_ENUM)
        if width > MAX_DIMENSION or height > MAX_DIMENSION or border:
            return self.reject(GL_INVALID_VALUE)
        context = self.contexts[self.current_object()]
        length = self.transfer_length(width, height, element, context.unpack)
        if length > MAX_TRANSFER:
            return self.reject(GL_INVALID_VALUE)
        source = ct.create_string_buffer(bytes(self.cpu.mem_read(address, length))) if address and length else None
        self.gl.glTexImage2D(target, level, internal, width, height, border, format, data_type, source)

    def read_pixels(self, x, y, width, height, format, data_type, output):
        if format != GL_RGBA or data_type != GL_UNSIGNED_BYTE:
            return self.reject(GL_INVALID_ENUM)
        if width > MAX_DIMENSION or height > MAX_DIMENSION:
            return self.reject(GL_INVALID_VALUE)
        context = self.contexts[self.current_object()]
        length = self.transfer_length(width, height, 4, context.pack)
        if length > MAX_TRANSFER:
            return self.reject(GL_INVALID_VALUE)
        if length:
            buffer = ct.create_string_buffer(length)
            self.gl.glReadPixels(x, y, width, height, format, data_type, buffer)
            self.cpu.mem_write(output, buffer.raw)

    def store_drawable(self, context, selector, target, layer):
        translated = self.contexts.get(context)
        if translated is None:
            return NATIVE
        if not layer or target != GL_RENDERBUFFER or context != self.current_object():
            self.runtime.log(f'ignored invalid guest EAGL drawable target=0x{target:x}, layer=0x{layer:x}')
            return 0
        if not self.make_host_current(translated):
            return 0
        display = self.runtime.display
        # The legacy fullscreen EAGL drawable is sized in UIKit points. Its
        # pixels are expanded to the virtual Retina display when presented.
        width, height = int(display.width / display.scale), int(display.height / display.scale)
        prior_error = self.gl.glGetError()
        if prior_error and not translated.error:
            translated.error = prior_error
        self.gl.glRenderbufferStorageEXT(target, GL_RGBA8, width, height)
        if self.gl.glGetError():
            self.runtime.log('CGL rejected storage for the guest EAGL drawable')
            return 0
        translated.drawable_size = width, height
        self.runtime.log(f'allocated {width}x{height} host storage for the guest EAGL drawable')
        return 1

    def present(self, context, selector, target):
        translated = self.contexts.get(context)
        if translated is None:
            return NATIVE
        if (target != GL_RENDERBUFFER or context != self.current_object() or not translated.drawable_size
                or not self.make_host_current(translated)):
            return 0
        if self.gl.glCheckFramebufferStatusEXT(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
            return 0
        if self.runtime.frame is None:
            return 1
        width, height = translated.drawable_size
        readback = ct.create_string_buffer(width * height * 4)
        self.gl.glPixelStorei(GL_PACK_ALIGNMENT, 1)
        try:
            self.gl.glReadPixels(0, 0, width, height, GL_BGRA, GL_UNSIGNED_BYTE, readback)
        finally:
            self.gl.glPixelStorei(GL_PACK_ALIGNMENT, translated.pack)
        pixel_rows = self.retina_pixels(readback.raw, width, height)
        if self.surface is None:
            display = self.runtime.display
            self.surface = self.runtime.surfaces.create(display.width, display.height, display.width * 4, 4, BGRA)
        self.cpu.mem_write(self.surface.address, bytes(pixel_rows))
        self.runtime.present_display((self.surface.identifier,), from_gles=True)
        self.active_frame_count += 1
        if self.active_frame_count == 1:
            self.runtime.log('presented the original app’s OpenGL ES frame through host CGL')
        return 1

    @staticmethod
    def retina_pixels(data, width, height):
        pixels = bytearray(width * height * 16)
        for y in range(height):
            source = data[(height - 1 - y) * width * 4:(height - y) * width * 4]
            row = bytearray(width * 8)
            for channel in range(4):
                row[channel::8] = row[4 + channel::8] = source[channel::4]
            pixels[y * width * 16:(y + 1) * width * 16] = row * 2
        return pixels
