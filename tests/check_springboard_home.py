# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Slide to unlock the stock iOS 6 SpringBoard and verify its Home grid."""
import argparse
import subprocess
import sys
import time
from pathlib import Path

from check_settings_frame import ROW_SIZE, battery_percentage_glyphs, decode_retina_frame


SPRINGBOARD = '/System/Library/CoreServices/SpringBoard.app/SpringBoard'
STARTUP_TIMEOUT = 260
WAKE_TIMEOUT = 55
UNLOCK_TIMEOUT = 80
LOCK_STATE_TIMEOUT = 5
GUEST_TIMEOUT = 450
LOCK_STATE_LINE = b"[guest] notify published state b'com.apple.springboard.lockstate' = "


def matching_pixels(pixels, bounds, matches):
    x0, y0, x1, y1 = bounds
    count = 0
    for y in range(y0, y1):
        row = y * ROW_SIZE + 1
        patch = pixels[row + x0 * 3:row + x1 * 3]
        count += sum(matches(r, g, b) for r, g, b in zip(patch[::3], patch[1::3], patch[2::3]))
    return count


def shows_home(pixels):
    # Check fixed stock artwork independently of the date, locale or wallpaper.
    regions = (
        ((34, 75, 148, 175), 2_000, lambda r, g, b: g > r + 55 and g > b + 55),  # Messages
        ((344, 74, 448, 170), 2_000, lambda r, g, b: r > 160 and g > 105 and r > g + 10 and g > b + 45),  # Photos
        ((517, 93, 581, 151), 400, lambda r, g, b: 25 < b < 160 and b > r + 20 and b > g + 10),  # Camera
        ((34, 428, 148, 525), 2_000, lambda r, g, b: r > 160 and g > 140 and min(r, g) > b + 30),  # Notes
        ((340, 603, 453, 700), 2_000, lambda r, g, b: b > r + 45 and b > g + 10),  # App Store
        ((490, 809, 602, 915), 2_000, lambda r, g, b: r > 140 and r > g + 30 and g > b + 20),  # Music
    )
    return all(matching_pixels(pixels, bounds, matches) >= minimum for bounds, minimum, matches in regions)


def shows_lock(pixels):
    def near_white(red, green, blue):
        return min(red, green, blue) > 188 and max(red, green, blue) - min(red, green, blue) < 14

    # Check the large clock, the left slider knob and the camera shortcut.
    regions = (((170, 60, 475, 177), 800), ((56, 830, 145, 898), 2_200),
               ((544, 853, 591, 879), 350))
    return all(matching_pixels(pixels, bounds, near_white) >= count for bounds, count in regions)


def wait_for_frame(guest, frame, tests, timeout, log_path):
    deadline = time.monotonic() + timeout
    stamp = None
    while guest.poll() is None and time.monotonic() < deadline:
        if frame.exists() and (current := frame.stat().st_mtime_ns) != stamp:
            stamp = current
            screenshot = frame.read_bytes()
            pixels = decode_retina_frame(screenshot)
            for name, matches in tests:
                if matches(pixels):
                    return name, screenshot
        time.sleep(0.25)
    expected = ' or '.join(name for name, _ in tests)
    raise RuntimeError(f'Original iOS 6 {expected} did not appear (guest exit {guest.poll()}, log {log_path})')


def wait_for_lock_state(guest, log_path, expected, *, from_offset=0):
    deadline = time.monotonic() + LOCK_STATE_TIMEOUT
    state = None
    with log_path.open('rb') as log:
        log.seek(from_offset)
        while guest.poll() is None and time.monotonic() < deadline:
            for line in log:
                if line.startswith(LOCK_STATE_LINE):
                    state = line[len(LOCK_STATE_LINE):].strip()
            if state == expected:
                return
            time.sleep(0.25)
    raise RuntimeError(f'SpringBoard did not publish lock state {expected.decode()} (log {log_path})')


def input_event(guest, event):
    guest.stdin.write((event + '\n').encode('ascii'))
    guest.stdin.flush()


def press(guest, name):
    input_event(guest, f'{name} down')
    time.sleep(0.15)
    input_event(guest, f'{name} up')


def slide_to_unlock(guest):
    input_event(guest, 'touch down 50 430')
    time.sleep(0.16)
    for x in range(63, 252, 11):
        input_event(guest, f'touch move {x} 430')
        time.sleep(0.11)
    time.sleep(0.6)
    input_event(guest, 'touch up 245 430')


def check(root, output, *, executable=None, environment=None, battery_reference=None):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    locked_frame = output / 'lock.png'
    home_frame = output / 'home.png'
    for screenshot in (frame, locked_frame, home_frame):
        screenshot.unlink(missing_ok=True)
    log_path = output / 'guest.log'
    runner = ([executable, '--emulate'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'emulate.py'])
    command = [*runner, '--root', root, '--dyld', root / 'usr/lib/dyld', '--argv0', SPRINGBOARD,
               '--configured', '--battery-level', '73', '--battery-percentage', '--frame', frame,
               '--input-stdin', '--trace', '--limit', '120000000',
               '--timeout', str(GUEST_TIMEOUT), root / SPRINGBOARD.lstrip('/')]
    reference_glyphs = battery_percentage_glyphs(battery_reference) if battery_reference is not None else None

    def shows_battery(pixels):
        glyphs = battery_percentage_glyphs(pixels)
        if len(glyphs) < 200:
            return False
        if reference_glyphs is None:
            return True
        # Match the stock Settings 73% glyphs across light and dark status bar styles.
        return len(glyphs & reference_glyphs) >= 0.85 * len(glyphs | reference_glyphs)

    with log_path.open('wb') as log, subprocess.Popen(command, env=environment, stdin=subprocess.PIPE,
                                                     stdout=log, stderr=log) as guest:
        try:
            lock = ('Lock screen with battery percentage', lambda pixels: shows_lock(pixels) and shows_battery(pixels))
            home = ('Home', shows_home)
            first, lock_screenshot = wait_for_frame(guest, frame, (lock, home), STARTUP_TIMEOUT, log_path)
            if first == home[0]:
                # Let the initial SpringBoard animations complete, then lock and wake it.
                time.sleep(12)
                press(guest, 'power')
                time.sleep(8)
                press(guest, 'home')
                _, lock_screenshot = wait_for_frame(guest, frame, (lock,), WAKE_TIMEOUT, log_path)
            locked_frame.write_bytes(lock_screenshot)
            time.sleep(4)
            wait_for_lock_state(guest, log_path, b'1')
            before_drag = log_path.stat().st_size
            slide_to_unlock(guest)
            home_with_percentage = ('Home with battery percentage',
                                    lambda pixels: shows_home(pixels) and shows_battery(pixels))
            _, home_screenshot = wait_for_frame(guest, frame, (home_with_percentage,), UNLOCK_TIMEOUT, log_path)
            wait_for_lock_state(guest, log_path, b'0', from_offset=before_drag)
            home_frame.write_bytes(home_screenshot)
            if 'IOKit battery properties: 73% unplugged' not in log_path.read_text(errors='replace'):
                raise RuntimeError(f'SpringBoard did not read the configured battery from IOKit ({log_path})')
            print('PASS: original iOS 6 SpringBoard unlocked and drew the Home grid, dock and battery percentage')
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
