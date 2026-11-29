"""Verify the first display frame from the original iOS 6 SpringBoard."""
import sys
from pathlib import Path

from check_settings_frame import ROW_SIZE, read_retina_frame
from check_springboard_home import shows_lock


def light_pixels(pixels, x0, y0, x1, y1):
    count = 0
    for y in range(y0, y1):
        row = y * ROW_SIZE + 1
        region = pixels[row + x0 * 3:row + x1 * 3]
        count += sum(r >= 100 and r == g == b for r, g, b in zip(region[::3], region[1::3], region[2::3]))
    return count


def check(path):
    pixels = read_retina_frame(path)
    # Since whole-bitmap layer commits reach the render server, the lock screen's window is
    # complete by the time SpringBoard first presents the display.
    if shows_lock(pixels):
        return 'lock screen'
    for x, y in ((80, 250), (600, 640), (320, 800)):
        start = y * ROW_SIZE + 1 + x * 3
        if any(pixels[start:start + 3]):
            raise ValueError(f'SpringBoard boot frame background is not black at ({x}, {y})')
    corner = 16 * ROW_SIZE + 1 + 16 * 3
    if not any(pixels[corner:corner + 3]) and light_pixels(pixels, 230, 300, 410, 510) >= 10_000:
        return 'centered Apple logo'
    # A configured device can first paint only the status bar over black: the carrier and the
    # battery, with the time following in a later frame.
    regions = (((5, 7, 200, 36), 300), ((588, 7, 636, 36), 90))
    if not any(pixels[40 * ROW_SIZE:]) and all(light_pixels(pixels, *box) >= minimum for box, minimum in regions):
        return 'status bar'
    raise ValueError('SpringBoard did not submit its original boot logo or status bar')


if __name__ == '__main__':
    content = check(Path(sys.argv[1]))
    print(f'PASS: original iOS 6 SpringBoard first frame contains its {content}')
