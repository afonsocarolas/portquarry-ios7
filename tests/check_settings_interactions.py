# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Tap and verify an original Settings switch on iPhone3,1 iOS 6.0 (10A403)."""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from check_settings_frame import ROW_SIZE, read_retina_frame


SWITCH_X, SWITCH_Y = 277, 251  # UIKit points for Do Not Disturb on the root list.
STARTUP_SETTLE = 8


def switch_colours(pixels):
    blue_pixels = 0
    for y in range(486, 519):
        start = y * ROW_SIZE + 1
        row = pixels[start + 480 * 3:start + 606 * 3]
        blue_pixels += sum(b > r + 32 and b > g + 10 and g > r + 10
                           for r, g, b in zip(row[::3], row[1::3], row[2::3]))
    anchor = 500 * ROW_SIZE + 1 + 405 * 3
    return blue_pixels, sum(pixels[anchor:anchor + 3])


def wait_for_switch(guest, frame, enabled, timeout):
    deadline = time.monotonic() + timeout
    stamp = None
    while guest.poll() is None and time.monotonic() < deadline:
        if frame.exists() and (current := frame.stat().st_mtime_ns) != stamp:
            stamp = current
            blue, background = switch_colours(read_retina_frame(frame))
            if background > 600 and (blue > 400) == enabled:
                return
        time.sleep(0.25)
    raise RuntimeError(f'Do Not Disturb did not display {"ON" if enabled else "OFF"} (guest exit {guest.poll()})')


def tap_switch(guest):
    guest.stdin.write(f'touch down {SWITCH_X} {SWITCH_Y}\n'.encode())
    guest.stdin.flush()
    time.sleep(0.3)
    guest.stdin.write(f'touch up {SWITCH_X} {SWITCH_Y}\n'.encode())
    guest.stdin.flush()


def check(root, output):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    frame.unlink(missing_ok=True)
    runner = Path(__file__).resolve().parents[1] / 'system_app.py'
    log_path = output / 'guest.log'
    with log_path.open('wb') as log:
        with subprocess.Popen([sys.executable, runner, '--root', root, '--frame', frame,
                               '--input-stdin', '--timeout', '260'], stdin=subprocess.PIPE,
                              stdout=log, stderr=log) as guest:
            try:
                wait_for_switch(guest, frame, False, 100)
                shutil.copyfile(frame, output / 'before.png')
                # The original app completes additional UIKit setup after its first frame.
                time.sleep(STARTUP_SETTLE)
                tap_switch(guest)
                wait_for_switch(guest, frame, True, 55)
                shutil.copyfile(frame, output / 'enabled.png')
                # The switch ignores a touch that lands while its animation is still running.
                time.sleep(1.5)
                tap_switch(guest)
                wait_for_switch(guest, frame, False, 55)
                shutil.copyfile(frame, output / 'restored.png')
            finally:
                if guest.poll() is None:
                    guest.terminate()
                    try:
                        guest.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        guest.kill()
    print('PASS: original iOS 6 Settings changed Do Not Disturb OFF → ON → OFF')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    arguments = parser.parse_args()
    check(arguments.root, arguments.output)
