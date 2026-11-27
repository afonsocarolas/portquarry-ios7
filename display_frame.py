"""Write pixels from a submitted iPhone framebuffer as a PNG."""
import os
import struct
import tempfile
import zlib


def png_chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


class DisplayFrame:
    def __init__(self, path):
        self.path = path
        self.last_pixels = None

    def capture(self, surface, read):
        return self.capture_bgra(surface.address, surface.width, surface.height, surface.stride, read)

    def capture_bgra(self, address, width, height, stride, read):
        pixels = bytes(read(address, stride * height))
        if pixels == self.last_pixels:
            return None
        row_size = width * 3 + 1
        scanlines = bytearray(row_size * height)
        for y in range(height):
            source = pixels[y * stride:y * stride + width * 4]
            target = y * row_size + 1
            end = target + width * 3
            scanlines[target:end:3] = source[2::4]
            scanlines[target + 1:end:3] = source[1::4]
            scanlines[target + 2:end:3] = source[0::4]
        painted = any(scanlines)
        if painted or self.last_pixels is not None:
            header = struct.pack('>2I5B', width, height, 8, 2, 0, 0, 0)
            png = (b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', header)
                   + png_chunk(b'IDAT', zlib.compress(scanlines, 3)) + png_chunk(b'IEND', b''))
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as output:
                temporary = output.name
                try:
                    output.write(png)
                    output.close()
                    os.replace(temporary, self.path)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            self.last_pixels = pixels
        return painted
