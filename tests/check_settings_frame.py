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


def status_bar_visible(pixels):
    # The stock 320-point status bar has a centered clock and a battery at its right edge.
    # Compare against the background on each scanline so both the light and dark styles pass.
    for x_start, x_end in ((275, 365), (590, 638)):
        contrast = 0
        for y in range(6, 32):
            row = y * ROW_SIZE + 1
            background = pixels[row + 225 * 3:row + 226 * 3]
            for x in range(x_start, x_end):
                rgb = pixels[row + x * 3:row + (x + 1) * 3]
                contrast += any(abs(value - reference) >= 45 for value, reference in zip(rgb, background))
        if contrast < 60:
            return False
    return True


def check_battery_artwork(low, medium, charging):
    def pixel(pixels, x, y):
        start = y * ROW_SIZE + 1 + x * 3
        return pixels[start:start + 3]

    def fill_columns(pixels):
        # Compare the battery interior with its unfilled right edge, excluding the border.
        return sum(sum(max(abs(a - b) for a, b in zip(pixel(pixels, x, y), pixel(pixels, 624, y))) >= 45
                       for y in range(13, 23)) >= 6 for x in range(596, 623))

    def lightning_shadow(pixels):
        # The stock charging symbol casts a dark shadow inside the otherwise filled icon.
        return sum(all(a - b >= 35 for a, b in zip(pixel(pixels, 601, y), pixel(pixels, x, y)))
                   for y in range(16, 22) for x in range(607, 614))

    if not 2 <= fill_columns(low) <= 8 or not 16 <= fill_columns(medium) <= 25:
        raise ValueError('The stock battery icon did not show distinct 12% and 73% fill levels')
    if lightning_shadow(medium) > 3 or lightning_shadow(charging) < 20:
        raise ValueError('The stock battery icon did not show a charging lightning bolt')


def battery_percentage_glyphs(pixels):
    glyphs = set()
    for y in range(10, 31):
        row = y * ROW_SIZE + 1
        background = pixels[row + 510 * 3:row + 511 * 3]
        for x in range(531, 590):
            rgb = pixels[row + x * 3:row + (x + 1) * 3]
            if max(abs(color - reference) for color, reference in zip(rgb, background)) >= 55:
                glyphs.add((x, y))
    return glyphs


def check_battery_percentage(hidden, low, medium):
    hidden_text, low_text, medium_text = map(battery_percentage_glyphs, (hidden, low, medium))
    if len(hidden_text) > 30 or min(len(low_text), len(medium_text)) < 200:
        raise ValueError('The original status bar did not toggle its battery percentage text')
    if len(low_text ^ medium_text) < 75:
        raise ValueError('The displayed battery percentage did not change with the configured charge level')


if __name__ == '__main__':
    try:
        check(Path(sys.argv[1]))
    except (OSError, ValueError, zlib.error) as error:
        sys.exit(str(error))
    print('PASS: original iOS 6 Settings painted the full Retina frame')
