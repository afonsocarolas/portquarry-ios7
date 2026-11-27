# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Wait for the stock iOS 6 Home grid to replace the boot framebuffer."""
import argparse
import subprocess
import sys
import time
from pathlib import Path

from check_settings_frame import ROW_SIZE, read_retina_frame


SPRINGBOARD = '/System/Library/CoreServices/SpringBoard.app/SpringBoard'


def matching_pixels(pixels, bounds, matches):
    x0, y0, x1, y1 = bounds
    count = 0
    for y in range(y0, y1):
        row = y * ROW_SIZE + 1
        patch = pixels[row + x0 * 3:row + x1 * 3]
        count += sum(matches(r, g, b) for r, g, b in zip(patch[::3], patch[1::3], patch[2::3]))
    return count


def shows_home(frame):
    pixels = read_retina_frame(frame)
    # Use four fixed stock icons; date, time, locale text and the wallpaper can vary.
    regions = (
        ((34, 75, 148, 175), lambda r, g, b: g > r + 55 and g > b + 55),       # Messages
        ((34, 428, 148, 525), lambda r, g, b: r > 160 and g > 140 and min(r, g) > b + 30),  # Notes
        ((340, 603, 453, 700), lambda r, g, b: b > r + 45 and b > g + 10),       # App Store
        ((490, 809, 602, 915), lambda r, g, b: r > 140 and r > g + 30 and g > b + 20),  # Music
    )
    return all(matching_pixels(pixels, bounds, matches) >= 2_000 for bounds, matches in regions)


def check(root, output, *, executable=None, environment=None):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'home.png'
    frame.unlink(missing_ok=True)
    log_path = output / 'guest.log'
    runner = ([executable, '--emulate'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'emulate.py'])
    command = [*runner, '--root', root, '--dyld', root / 'usr/lib/dyld',
               '--argv0', SPRINGBOARD, '--configured', '--frame', frame, '--trace',
               '--limit', '120000000', '--timeout', '205', root / SPRINGBOARD.lstrip('/')]
    with log_path.open('wb') as log, subprocess.Popen(command, env=environment, stdout=log, stderr=log) as guest:
        try:
            deadline = time.monotonic() + 200
            stamp = None
            while guest.poll() is None and time.monotonic() < deadline:
                if frame.exists() and (current := frame.stat().st_mtime_ns) != stamp:
                    stamp = current
                    if shows_home(frame):
                        print('PASS: original iOS 6 SpringBoard drew the Home icon grid and dock')
                        return
                time.sleep(0.25)
            raise RuntimeError(f'Original iOS 6 Home did not appear (guest exit {guest.poll()}, log {log_path})')
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    guest.kill()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    check(args.root, args.output)
