"""Populate the iOS 5 icon cache from the mounted firmware's own artwork."""
import ctypes as ffi
import os
import struct
from contextlib import ExitStack


CACHE_DIRECTORY = '/var/mobile/Library/Caches/com.apple.IconsCache'
SYSTEM_VERSION = '/System/Library/CoreServices/SystemVersion.plist'
RETINA_ICON_NAMES = ('icon@2x~iphone.png', 'icon@2x.png', 'icon-celsius@2x.png')
BGRA_BITMAP_INFO = 0x2002  # kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst


class Rect(ffi.Structure):
    _fields_ = [(name, ffi.c_double) for name in ('x', 'y', 'width', 'height')]


def framework(name):
    return ffi.CDLL(f'/System/Library/Frameworks/{name}.framework/{name}')


def bind(library, name, result, *parameters):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = parameters
    return function


class IconDecoder:
    def __init__(self):
        cf = framework('CoreFoundation')
        cg = framework('CoreGraphics')
        image = framework('ImageIO')
        ref, size = ffi.c_void_p, ffi.c_size_t
        self.release = bind(cf, 'CFRelease', None, ref)
        self.url = bind(cf, 'CFURLCreateFromFileSystemRepresentation', ref,
                        ref, ffi.c_char_p, ffi.c_long, ffi.c_bool)
        self.source = bind(image, 'CGImageSourceCreateWithURL', ref, ref, ref)
        self.decode = bind(image, 'CGImageSourceCreateImageAtIndex', ref, ref, size, ref)
        self.width = bind(cg, 'CGImageGetWidth', size, ref)
        self.height = bind(cg, 'CGImageGetHeight', size, ref)
        self.colorspace = bind(cg, 'CGColorSpaceCreateDeviceRGB', ref)
        self.context = bind(cg, 'CGBitmapContextCreate', ref, ref, size, size, size, size, ref, ffi.c_uint32)
        self.draw = bind(cg, 'CGContextDrawImage', None, ref, Rect, ref)

    def bitmap(self, path):
        with ExitStack() as release:
            def own(reference):
                if not reference:
                    raise ValueError(f'cannot decode icon {path.name}')
                release.callback(self.release, reference)
                return reference

            path_bytes = os.fsencode(path)
            url = own(self.url(None, path_bytes, len(path_bytes), False))
            source = own(self.source(url, None))
            image = own(self.decode(source, 0, None))
            width, height = self.width(image), self.height(image)
            if (width, height) != (118, 120):
                raise ValueError(f'unexpected retina icon size in {path.name}')
            offset = 64
            stride = (width * 4 + 63) & -64
            bitmap = bytearray(offset + height * stride)
            struct.pack_into('<7I', bitmap, 0, offset, width, height, stride, 8, 32, BGRA_BITMAP_INFO)
            pixels = (ffi.c_ubyte * (height * stride)).from_buffer(bitmap, offset)
            colorspace = own(self.colorspace())
            context = own(self.context(pixels, width, height, 8, stride, colorspace, BGRA_BITMAP_INFO))
            self.draw(context, Rect(0, 0, width, height), image)
        return bitmap


def seed_icon_cache(filesystem, applications, trace):
    decoder = IconDecoder()
    if not filesystem.path(CACHE_DIRECTORY).is_dir():
        filesystem.mkdir(CACHE_DIRECTORY, 0o700)

    def write(name, data):
        path = f'{CACHE_DIRECTORY}/{name}'
        if not filesystem.path(path).exists():
            with filesystem.open_writable(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600) as output:
                output.write(data)

    write('__system_version_info__', filesystem.path(SYSTEM_VERSION).read_bytes())
    for identifier, record in applications.items():
        if not identifier or '/' in identifier or '\0' in identifier:
            continue
        bundle = record['Path']
        names = {name.lower(): name for name, _ in filesystem.directory_entries(bundle)}
        asset = next((names[name] for name in RETINA_ICON_NAMES if name in names), None)
        if asset is None:
            continue
        try:
            bitmap = decoder.bitmap(filesystem.path(f'{bundle}/{asset}'))
        except (OSError, ValueError) as error:
            trace(f'guest icon cache: {error}')
            continue
        for variant in (15, 25):
            write(f'{identifier}_defaultRole-defaultIcon-{variant}', bitmap)
