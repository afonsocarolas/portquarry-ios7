"""Host OpenGL for the guest OpenGL ES bridge: CGL on macOS, EAGL on iOS."""
import ctypes as ct
import re
import sys


def desktop_shader(source):
    source = re.sub(rb'(?m)^[ \t]*#version[ \t]+100\b[^\n]*(?:\n|$)', b'', source, count=1)
    source = re.sub(rb'\bprecision\s+(?:lowp|mediump|highp)\s+\w+\s*;', b'', source)
    source = re.sub(rb'\b(?:lowp|mediump|highp)\b', b'', source)
    return b'#version 120\n' + source


class CGLHost:
    """Desktop OpenGL in the legacy profile, which accepts both fixed-function and GLSL 1.20 drawing."""
    name = 'macOS CGL'
    read_format = 0x80e1  # GL_BGRA

    def __init__(self):
        self.gl = ct.CDLL('/System/Library/Frameworks/OpenGL.framework/OpenGL')
        pointer, integer = ct.c_void_p, ct.c_int
        for name, arguments in (
            ('CGLChoosePixelFormat', (ct.POINTER(integer), ct.POINTER(pointer), ct.POINTER(integer))),
            ('CGLCreateContext', (pointer, pointer, ct.POINTER(pointer))),
            ('CGLDestroyPixelFormat', (pointer,)),
            ('CGLDestroyContext', (pointer,)),
            ('CGLSetCurrentContext', (pointer,)),
        ):
            function = getattr(self.gl, name)
            function.argtypes = arguments
            function.restype = integer

    def create_context(self, api):
        pixel_format = ct.c_void_p()
        count = ct.c_int()
        attributes = (ct.c_int * 3)(99, 0x1000, 0)  # kCGLPFAOpenGLProfile, kCGLOGLPVersion_Legacy
        if self.gl.CGLChoosePixelFormat(attributes, ct.byref(pixel_format), ct.byref(count)) or not pixel_format:
            return None
        handle = ct.c_void_p()
        try:
            if self.gl.CGLCreateContext(pixel_format, None, ct.byref(handle)) or not handle:
                return None
        finally:
            self.gl.CGLDestroyPixelFormat(pixel_format)
        return handle

    def make_current(self, handle, api):
        return not self.gl.CGLSetCurrentContext(handle)

    def destroy(self, handle):
        self.gl.CGLDestroyContext(handle)

    def shader(self, source):
        return desktop_shader(source)


class _Function:
    """One guest-facing GL entry point, resolved against the current context's API."""

    def __init__(self, host, name):
        self.host = host
        self.name = name
        self.targets = {}
        for api in (1, 2):
            target = getattr(host.library, host.translate(name, api), None)
            if target is not None:
                self.targets[api] = target
        if not self.targets:
            raise AttributeError(name)

    @property
    def argtypes(self):
        return next(iter(self.targets.values())).argtypes

    @argtypes.setter
    def argtypes(self, value):
        if value is not None and self.name == 'glOrtho':
            value = tuple(ct.c_float if kind is ct.c_double else kind for kind in value)
        for target in self.targets.values():
            target.argtypes = value

    @property
    def restype(self):
        return next(iter(self.targets.values())).restype

    @restype.setter
    def restype(self, value):
        for target in self.targets.values():
            target.restype = value

    def __call__(self, *arguments):
        target = self.targets.get(self.host.current_api) or next(iter(self.targets.values()))
        return target(*arguments)


class _Library:
    def __init__(self, host):
        object.__setattr__(self, '_host', host)
        object.__setattr__(self, '_functions', {})

    def __getattr__(self, name):
        function = self._functions.get(name)
        if function is None:
            function = self._functions[name] = _Function(self._host, name)
        return function


class EAGLHost:
    """OpenGL ES on iOS. Each guest context gets a host context of the same API version."""
    name = 'iOS EAGL'
    # OpenGL ES guarantees RGBA readback only; device GPUs reject BGRA here.
    read_format = 0x1908  # GL_RGBA

    def __init__(self):
        self.library = ct.CDLL('/System/Library/Frameworks/OpenGLES.framework/OpenGLES')
        self.gl = _Library(self)
        self.current_api = 0
        objc = ct.CDLL('/usr/lib/libobjc.A.dylib')
        objc.objc_getClass.restype = ct.c_void_p
        objc.objc_getClass.argtypes = [ct.c_char_p]
        objc.sel_registerName.restype = ct.c_void_p
        objc.sel_registerName.argtypes = [ct.c_char_p]
        send = ('objc_msgSend', objc)
        self.send = ct.CFUNCTYPE(ct.c_void_p, ct.c_void_p, ct.c_void_p)(send)
        self.send_integer = ct.CFUNCTYPE(ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_ulong)(send)
        self.send_object = ct.CFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_void_p, ct.c_void_p)(send)
        self.context_class = objc.objc_getClass(b'EAGLContext')
        self.selectors = {name: objc.sel_registerName(name) for name in
                          (b'alloc', b'initWithAPI:', b'setCurrentContext:', b'release')}
        if not self.context_class:
            raise OSError('OpenGL ES is unavailable on this device')

    @staticmethod
    def translate(name, api):
        if name.endswith('EXT'):
            return name[:-3] + ('OES' if api == 1 else '')
        if name == 'glOrtho':
            return 'glOrthof'
        return name

    def create_context(self, api):
        allocated = self.send(self.context_class, self.selectors[b'alloc'])
        handle = self.send_integer(allocated, self.selectors[b'initWithAPI:'], api) if allocated else None
        return ct.c_void_p(handle) if handle else None

    def make_current(self, handle, api):
        target = handle.value if handle is not None else None
        if not self.send_object(self.context_class, self.selectors[b'setCurrentContext:'], target):
            return False
        self.current_api = api if handle is not None else 0
        return True

    def destroy(self, handle):
        self.send(handle.value, self.selectors[b'release'])

    def shader(self, source):
        return bytes(source)


def open_host():
    return EAGLHost() if sys.platform == 'ios' else CGLHost()
