"""Verify the firmware smoke test captured a full Retina Settings frame."""
import struct
import sys
import zlib
from pathlib import Path


WIDTH = 640
HEIGHT = 960
ROW_SIZE = 1 + WIDTH * 3  # DisplayFrame writes unfiltered RGB scanlines.


def read_retina_frame(path):
    return decode_retina_frame(path.read_bytes())


def decode_retina_frame(data):
    signature = b'\x89PNG\r\n\x1a\n'
    if not data.startswith(signature):
        raise ValueError('Expected a PNG from the guest framebuffer')
    compressed = bytearray()
    offset = len(signature)
    expected_header = struct.pack('>2I5B', WIDTH, HEIGHT, 8, 2, 0, 0, 0)
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from('>I4s', data, offset)
        payload = data[offset + 8:offset + 8 + length]
        if kind == b'IHDR' and payload != expected_header:
            raise ValueError('Expected a 640 × 960 RGB frame')
        if kind == b'IDAT':
            compressed.extend(payload)
        offset += 12 + length

    pixels = zlib.decompress(compressed)
    if len(pixels) != HEIGHT * ROW_SIZE:
        raise ValueError('The guest frame is incomplete')
    return pixels


def check(path):
    pixels = read_retina_frame(path)
    for x, y in ((40, 120), (600, 120), (40, 900), (600, 900)):
        start = y * ROW_SIZE + 1 + x * 3
        if not any(pixels[start:start + 3]):
            raise ValueError(f'Settings did not paint the screen at ({x}, {y})')


if __name__ == '__main__':
    try:
        check(Path(sys.argv[1]))
    except (OSError, ValueError, zlib.error) as error:
        sys.exit(str(error))
    print('PASS: original iOS 6 Settings painted the full Retina frame')
