"""Verify that original SpringBoard submitted the centered iOS 6 boot logo."""
import sys
from pathlib import Path

from check_settings_frame import ROW_SIZE, read_retina_frame


def check(path):
    pixels = read_retina_frame(path)
    light_pixels = 0
    for y in range(300, 510):
        start = y * ROW_SIZE + 1 + 230 * 3
        region = pixels[start:start + 180 * 3]
        light_pixels += sum(r >= 100 and r == g == b for r, g, b in zip(region[::3], region[1::3], region[2::3]))
    if light_pixels < 10_000:
        raise ValueError('SpringBoard did not submit the original centered boot logo')
    for x, y in ((16, 16), (80, 250), (600, 640), (320, 800)):
        start = y * ROW_SIZE + 1 + x * 3
        if any(pixels[start:start + 3]):
            raise ValueError(f'SpringBoard boot frame background is not black at ({x}, {y})')


if __name__ == '__main__':
    check(Path(sys.argv[1]))
    print('PASS: original iOS 6 SpringBoard rendered the boot logo')
