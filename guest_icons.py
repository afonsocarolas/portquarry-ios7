"""Populate the SpringBoard icon cache from the original app bundle artwork."""
import ctypes as ffi
import os
import struct
from contextlib import ExitStack
from pathlib import PurePosixPath

from firmware_profile import SYSTEM_VERSION


CACHE_DIRECTORY = '/var/mobile/Library/Caches/com.apple.IconsCache'
RETINA_ICON_NAMES = ('icon@2x~iphone.png', 'icon@2x.png', 'icon-57@2x.png', 'icon-celsius@2x.png')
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
        self.rounded = bind(cg, 'CGPathCreateWithRoundedRect', ref, Rect, ffi.c_double, ffi.c_double, ref)
        self.add_path = bind(cg, 'CGContextAddPath', None, ref, ref)
        self.clip = bind(cg, 'CGContextClip', None, ref)

    def bitmap(self, path, *, legacy=False):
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
            size = self.width(image), self.height(image)
            width, height = 118, 120
            allowed_sizes = {(width, height), (57, 57), (114, 114), (120, 120)} if legacy else {(width, height)}
            if size not in allowed_sizes:
                raise ValueError(f'unexpected icon size in {path.name}')
            offset = 64
            stride = (width * 4 + 63) & -64
            bitmap = bytearray(offset + height * stride)
            struct.pack_into('<7I', bitmap, 0, offset, width, height, stride, 8, 32, BGRA_BITMAP_INFO)
            pixels = (ffi.c_ubyte * (height * stride)).from_buffer(bitmap, offset)
            colorspace = own(self.colorspace())
            context = own(self.context(pixels, width, height, 8, stride, colorspace, BGRA_BITMAP_INFO))
            area = Rect(0, 0, width, height)
            if legacy:
                # An app's own artwork is square; SpringBoard's cache holds it with rounded corners,
                # at the top of a cell that leaves room for the shadow.
                area = Rect(2, 5, 114, 114)
                outline = own(self.rounded(area, 20, 20, None))
                self.add_path(context, outline)
                self.clip(context)
            self.draw(context, area, image)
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
        candidates = list(RETINA_ICON_NAMES)
        phone_icons = record.get('CFBundleIcons')
        primary = phone_icons.get('CFBundlePrimaryIcon') if isinstance(phone_icons, dict) else None
        declared = primary.get('CFBundleIconFiles') if isinstance(primary, dict) else None
        if isinstance(declared, list):
            for name in declared:
                if not isinstance(name, str) or PurePosixPath(name).name != name:
                    continue
                stem = name.lower().removesuffix('.png')
                if stem.endswith('@2x~iphone'):
                    candidates.append(f'{stem}.png')
        legacy = record['ApplicationType'] == 'User'
        if legacy:
            listed = record.get('CFBundleIconFiles')
            icons = listed if isinstance(listed, list) else []
            # Later apps list every size under CFBundleIcons; the Home screen icon is the 57 or 60 point one.
            primary_icons = [name for name in (declared if isinstance(declared, list) else []) if isinstance(name, str)]
            primary_icons.sort(key=lambda name: 0 if '57' in name else 1 if '60' in name else 2)
            for name in [*icons, record.get('CFBundleIconFile'), 'Icon.png', *primary_icons]:
                if not isinstance(name, str) or PurePosixPath(name).name != name:
                    continue
                stem = PurePosixPath(name).stem.lower()
                candidates.extend([f'{stem}@2x.png', f'{stem}.png', name.lower()])
        bitmap = None
        for asset in dict.fromkeys(names[name] for name in candidates if name in names):
            try:
                bitmap = decoder.bitmap(filesystem.path(f'{bundle}/{asset}'), legacy=legacy)
                break
            except (OSError, ValueError) as error:
                trace(f'guest icon cache: {error}')
        if bitmap is None:
            continue
        for variant in (15, 25):
            write(f'{identifier}_defaultRole-defaultIcon-{variant}', bitmap)
