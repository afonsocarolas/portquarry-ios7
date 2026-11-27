"""Guest IOKit ABI for the iPhone 4's built-in display."""
import plistlib
import struct
from dataclasses import dataclass


DISPLAY_CLASS = b'AppleM2CLCD'
NDR = b'\0\0\0\0\1\0\0\0'
IO_NOT_SUPPORTED = 0xe00002c7
IO_BAD_ARGUMENT = 0xe00002c2


@dataclass
class IOCall:
    selector: int
    scalars: tuple
    data: bytes
    bytes_out: int
    scalars_out: int

    @classmethod
    def parse(cls, body):
        if len(body) < 60 or body[:8] != NDR:
            return None
        selector, count = struct.unpack_from('<2I', body, 8)
        if count > 16 or 60 + count * 8 > len(body):
            return None
        scalars = struct.unpack_from(f'<{count}Q', body, 16)
        offset = 16 + 8 * count
        byte_count, = struct.unpack_from('<I', body, offset)
        after_bytes = offset + 4 + ((byte_count + 3) & -4)
        if byte_count > 4096 or after_bytes + 40 != len(body):
            return None
        bytes_out, scalars_out = struct.unpack_from('<2I', body, after_bytes + 16)
        if any(body[after_bytes:after_bytes + 16]) or any(body[after_bytes + 24:]):
            return None  # This path uses inline input and output only.
        return cls(selector, scalars, body[offset + 4:offset + 4 + byte_count], bytes_out, scalars_out)

    def reply(self, scalars=(), data=b''):
        if len(scalars) > self.scalars_out or len(data) > self.bytes_out:
            return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        padded = data + bytes(-len(data) % 4)
        return (NDR + struct.pack('<2I', 0, len(data)) + padded
                + struct.pack(f'<I{len(scalars)}Q', len(scalars), *scalars) + bytes(8))


class MobileDisplay:
    connection_id = 1
    width = 640
    height = 960
    scale = 2.0

    def __init__(self, default_surface=None, present=None):
        self.default_surface = default_surface
        self.present = present
        self.swap_id = 0
        self.completed_swap = 0
        self.layers = (0, 0, 0)

    @staticmethod
    def matches(xml):
        try:
            return plistlib.loads(xml, fmt=plistlib.FMT_XML) == {'IOProviderClass': DISPLAY_CLASS.decode()}
        except (ValueError, plistlib.InvalidFileException):
            return False

    @staticmethod
    def open_type(body, task):
        if (len(body) != 52 or body[28:36] != NDR or body[40:48] != NDR or any(body[16:24])
                or body[27] != 1 or any(body[48:])):
            return None
        count, owner = struct.unpack_from('<2I', body)
        if count == 2 and owner == task and body[14:16] == b'\x13\0':
            return struct.unpack_from('<I', body, 36)[0]
        return None

    def call(self, body, trace):
        request = IOCall.parse(body)
        if request is None:
            return NDR + struct.pack('<I', IO_BAD_ARGUMENT)
        trace(f'IOMobileFramebuffer method {request.selector}')
        if not request.scalars and not request.data:
            if request.selector == 3 and self.default_surface is not None:  # default layer surface
                return request.reply((self.default_surface(),))
            if request.selector == 7:  # display ID
                return request.reply((self.connection_id,))
            if request.selector == 8:  # display size
                return request.reply((self.width, self.height))
            if request.selector == 4 and self.present is not None and request.scalars_out:
                self.swap_id = self.swap_id % 0xffffffff + 1
                return request.reply((self.swap_id,))
        if request.selector == 5 and self.present is not None and not request.scalars and len(request.data) == 0xd8:
            swap_id, *layers = struct.unpack_from('<4I', request.data)
            updated, = struct.unpack_from('<I', request.data, 0xb8)
            pending = tuple(identifier if updated & (1 << index) else self.layers[index]
                            for index, identifier in enumerate(layers))
            layer_ids = tuple(identifier for identifier in pending if identifier)
            trace(f'IOMobileFramebuffer swap {swap_id}, layers={pending}, updated=0x{updated:08x}')
            if self.swap_id and swap_id == self.swap_id and self.present(layer_ids):
                self.layers = pending
                self.completed_swap = swap_id
                return request.reply()
        if request.selector == 6 and len(request.scalars) == 3 and not request.data:
            swap_id = request.scalars[0]
            if 0 < swap_id <= self.completed_swap:
                return request.reply()
        return NDR + struct.pack('<I', IO_NOT_SUPPORTED)
