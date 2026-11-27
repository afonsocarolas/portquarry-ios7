"""Pixel storage for the iPhone 4 IOSurface and display interfaces."""
import plistlib
import struct
from dataclasses import dataclass

from mobile_display import IO_BAD_ARGUMENT, IO_NOT_SUPPORTED, NDR, IOCall


SURFACE_CLASS = b'IOCoreSurfaceRoot'
BGRA = int.from_bytes(b'BGRA', 'big')
MAX_DIMENSION = 8192
MAX_ELEMENT_BYTES = 16
MAX_ALLOCATION = 64 * 1024 * 1024


@dataclass
class Surface:
    identifier: int
    address: int
    size: int
    width: int
    height: int
    stride: int
    bytes_per_element: int
    pixel_format: int
    shared_info: int
    seed: int = 0
    use_count: int = 0

    def client_info(self, *, wide_addresses=False):
        if wide_addresses:
            # 10A403 stores both pointer fields as uint64_t before the metadata.
            data = bytearray(0x548)
            struct.pack_into('<2Q7I', data, 0, self.address, self.shared_info, self.identifier, self.size,
                             self.width, self.height, self.stride, 0, self.pixel_format)
            struct.pack_into('<H2B', data, 0x38, self.bytes_per_element, 1, 1)
            return bytes(data)
        data = bytearray(0x540)
        struct.pack_into('<9I', data, 0, self.address, 0, self.identifier, self.size,
                         self.width, self.height, self.stride, 0, self.pixel_format)
        struct.pack_into('<H', data, 0x30, self.bytes_per_element)
        struct.pack_into('<2I', data, 0x34, self.seed, self.shared_info)
        return bytes(data)


class SurfacePort:
    def __init__(self, surface):
        self.surface = surface

    def call(self, body, trace):
        request = IOCall.parse(body)
        if request is None:
            return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        if request.selector == 0 and not request.scalars and not request.data and request.bytes_out == 0x548:
            trace(f'IOSurface imported {self.surface.identifier} from a Mach port')
            return request.reply(data=self.surface.client_info(wide_addresses=True))
        return NDR + struct.pack('<I', IO_NOT_SUPPORTED)


class GuestSurfaces:
    def __init__(self, allocate, write, *, wide_addresses=False):
        self.allocate = allocate
        self.write = write
        self.wide_addresses = wide_addresses
        self.surfaces = {}
        self.next_id = 1

    @staticmethod
    def matches(xml):
        try:
            return plistlib.loads(xml, fmt=plistlib.FMT_XML) == {'IONameMatch': SURFACE_CLASS.decode()}
        except (ValueError, plistlib.InvalidFileException):
            return False

    def export_port(self, identifier):
        if self.wide_addresses and (surface := self.surfaces.get(identifier)) is not None:
            return SurfacePort(surface)
        return None

    def create(self, width, height, stride, bytes_per_element, pixel_format, size=None):
        size = height * stride if size is None else size
        surface = Surface(self.next_id, self.allocate(size), size, width, height,
                          stride, bytes_per_element, pixel_format, self.allocate(4096))
        self.surfaces[surface.identifier] = surface
        self.next_id += 1
        return surface

    def create_with_properties(self, data):
        try:
            properties = plistlib.loads(data.rstrip(b'\0'), fmt=plistlib.FMT_XML)
        except (ValueError, plistlib.InvalidFileException):
            return None
        if not isinstance(properties, dict) or 'IOSurfacePlaneInfo' in properties:
            return None
        width = properties.get('IOSurfaceWidth', 0)
        height = properties.get('IOSurfaceHeight', 0)
        element = properties.get('IOSurfaceBytesPerElement', 1)
        pixel_format = properties.get('IOSurfacePixelFormat', 0)
        if not all(type(value) is int for value in (width, height, element, pixel_format)):
            return None
        stride = properties.get('IOSurfaceBytesPerRow', width * element)
        if type(stride) is not int:
            return None
        size = properties.get('IOSurfaceAllocSize', stride * height)
        if (type(size) is not int or not 0 < width <= MAX_DIMENSION or not 0 < height <= MAX_DIMENSION
                or not 0 < element <= MAX_ELEMENT_BYTES or not 0 <= pixel_format <= 0xffffffff
                or not width * element <= stride or not stride * height <= size <= MAX_ALLOCATION):
            return None
        return self.create(width, height, stride, element, pixel_format, size)

    def call(self, body, trace):
        request = IOCall.parse(body)
        if request is None:
            return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        trace(f'IOSurface method {request.selector}, args={request.scalars}, output={request.bytes_out}')
        client_info_size = 0x548 if self.wide_addresses else 0x540
        if request.selector == 0 and not request.scalars and request.bytes_out >= client_info_size:
            try:
                surface = self.create_with_properties(request.data)
            except OSError:
                return NDR + struct.pack('<I', 0xe00002bd)  # kIOReturnNoMemory
            if surface is not None:
                trace(f'IOSurface created {surface.identifier}: {surface.width}x{surface.height}, stride={surface.stride}')
                return request.reply(data=surface.client_info(wide_addresses=self.wide_addresses))
            return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        if request.selector == 6 and len(request.scalars) == 1 and not request.data:
            surface = self.surfaces.get(request.scalars[0])
            if surface is not None:
                return request.reply(data=surface.client_info(wide_addresses=self.wide_addresses))
        if self.wide_addresses and not request.data:
            if request.selector == 16 and not request.scalars and request.bytes_out == 20:
                # Offset and row alignment masks, followed by the row, width, and height limits.
                limits = (4095, 63, MAX_ALLOCATION, MAX_DIMENSION, MAX_DIMENSION)
                return request.reply(data=struct.pack('<5I', *limits))
            if request.selector in (17, 18, 25) and len(request.scalars) == 1:
                surface = self.surfaces.get(request.scalars[0])
                if surface is None:
                    return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
                if request.selector == 25:  # IOSurfaceIsTiled
                    return request.reply(scalars=(0,))
                # IOSurfaceIsInUse reads the global use count in the shared metadata.
                count = surface.use_count + (1 if request.selector == 17 else -1)
                if not 0 <= count <= 0xffffffff:
                    return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
                surface.use_count = count
                self.write(surface.shared_info + 12, struct.pack('<I', count))
                return request.reply()
        if request.selector in (2, 3) and not request.scalars and len(request.data) == 12:
            identifier, options, _ = struct.unpack('<3I', request.data)
            surface = self.surfaces.get(identifier)
            if surface is not None and request.selector == 2:
                return request.reply(data=surface.client_info(wide_addresses=self.wide_addresses))
            if surface is not None and request.bytes_out >= 4:
                if not options & 1:  # kIOSurfaceLockReadOnly
                    surface.seed = (surface.seed + 1) & 0xffffffff
                    self.write(surface.shared_info + 8, struct.pack('<I', surface.seed))
                return request.reply(data=struct.pack('<I', surface.seed))
        return NDR + struct.pack('<I', IO_NOT_SUPPORTED)
