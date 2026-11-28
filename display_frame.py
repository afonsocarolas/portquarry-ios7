"""Transport pixels from a submitted iPhone framebuffer as a PNG."""
import os
import struct
import tempfile
import zlib


PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def png_chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def read_bgra_frame(path, width, height):
    """Read back a PNG written by DisplayFrame for a guest display surface."""
    row_size = width * 3 + 1
    size = row_size * height
    maximum = size + 65536
    with path.open('rb') as source:
        png = source.read(maximum + 1)
    header = PNG_SIGNATURE + png_chunk(b'IHDR', struct.pack('>2I5B', width, height, 8, 2, 0, 0, 0))
    end = png_chunk(b'IEND', b'')
    offset = len(header)
    if len(png) > maximum or not png.startswith(header) or not png.endswith(end):
        raise ValueError('invalid guest display frame header')
    chunk_size, kind = struct.unpack_from('>I4s', png, offset)
    if kind != b'IDAT' or offset + 12 + chunk_size + len(end) != len(png):
        raise ValueError('unexpected guest display frame layout')
    data = png[offset + 8:offset + 8 + chunk_size]
    if png[offset:-len(end)] != png_chunk(b'IDAT', data):
        raise ValueError('invalid guest display frame checksum')
    inflater = zlib.decompressobj()
    try:
        rows = inflater.decompress(data, size + 1)
    except zlib.error as error:
        raise ValueError('could not decompress guest display frame') from error
    if len(rows) != size or not inflater.eof or inflater.unused_data or any(rows[::row_size]):
        raise ValueError('invalid guest display frame pixels')
    bgra = bytearray(b'\0\0\0\xff' * (width * height))
    for y in range(height):
        source = rows[y * row_size + 1:(y + 1) * row_size]
        start, stop = 4 * y * width, 4 * (y + 1) * width
        bgra[start:stop:4], bgra[start + 1:stop:4], bgra[start + 2:stop:4] = source[2::3], source[1::3], source[::3]
    return bytes(bgra)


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
            png = (PNG_SIGNATURE + png_chunk(b'IHDR', header)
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
