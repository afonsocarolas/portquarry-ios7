# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify original iOS 6 Photos against its live guest assetsd."""
import argparse
import subprocess
import sys
import time
from pathlib import Path

from check_settings_frame import ROW_SIZE, status_bar_visible
from check_springboard_home import input_event, matching_pixels, wait_for_frame


TOUCH_RECEIVED = b'[guest] Mach received id=123 on guest thread 1 '
TOUCH_TIMEOUT = 20


def shows_empty_albums(pixels):
    return (status_bar_visible(pixels)
            and matching_pixels(pixels, (235, 57, 405, 102), lambda r, g, b: min(r, g, b) > 220) >= 1_000
            and matching_pixels(pixels, (12, 55, 75, 112), lambda r, g, b: min(r, g, b) > 220) >= 180
            and matching_pixels(pixels, (61, 350, 240, 545), lambda r, g, b: 185 < r < 220 and b > g + 4 > r) >= 8_000
            and matching_pixels(pixels, (145, 657, 495, 708),
                                lambda r, g, b: 105 < r < 140 and 115 < g < 160 and 130 < b < 170) >= 1_500)


def shows_new_album(pixels):
    navy = matching_pixels(pixels, (35, 160, 605, 253), lambda r, g, b: r < 30 and g < 45 and b > g + 20)
    regions = (((175, 112, 465, 177), 1_400), ((65, 268, 575, 317), 22_000), ((100, 345, 300, 432), 750))
    if navy < 12_000 or not all(matching_pixels(pixels, bounds, lambda r, g, b: min(r, g, b) > 205) >= minimum
                              for bounds, minimum in regions):
        return False
    # UIKit's pop animation can already paint the keyboard and text while its alert
    # is still too large or small. At rest its title field begins 30 points from the edge.
    row = 292 * ROW_SIZE + 1
    field = next((x for x in range(30, 125) if min(pixels[row + x * 3:row + x * 3 + 3]) >= 235), None)
    if field is None or not 58 <= field <= 62:
        return False
    # The native Q, W and E key caps each contain both a light background and a dark glyph.
    keys = ((12, 565, 53, 620), (75, 565, 116, 620), (140, 565, 180, 620))
    return all(matching_pixels(pixels, bounds, lambda r, g, b: min(r, g, b) > 203) >= 1_000
               and matching_pixels(pixels, bounds, lambda r, g, b: max(r, g, b) < 50) >= 200 for bounds in keys)


def shows_typed_title(pixels):
    # The native text replaces a light gray placeholder and enables the Save button.
    return (shows_new_album(pixels)
            and matching_pixels(pixels, (76, 276, 156, 308), lambda r, g, b: max(r, g, b) < 95) >= 100
            and matching_pixels(pixels, (407, 377, 510, 415), lambda r, g, b: min(r, g, b) > 220) >= 500)


def tap(guest, log_path, x, y):
    # Let UIKit receive the down event before sending up. A busy run loop can
    # hold both phases of a host-timed click until the same native receive batch.
    with log_path.open('rb') as trace:
        trace.seek(0, 2)
        for phase in ('down', 'up'):
            input_event(guest, f'touch {phase} {x} {y}')
            deadline = time.monotonic() + TOUCH_TIMEOUT
            while guest.poll() is None and time.monotonic() < deadline:
                if any(line.startswith(TOUCH_RECEIVED) for line in trace):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError(f'Photos did not receive touch {phase} at ({x}, {y}) (log {log_path})')
            if phase == 'down':
                time.sleep(0.25)


def check(root, output, *, executable=None, environment=None):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    frame.unlink(missing_ok=True)
    log_path = output / 'photos.log'
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command = [*runner, '--root', root, '--system-app', 'com.apple.mobileslideshow', '--frame', frame,
               '--input-stdin', '--trace', '--timeout', '180']
    with log_path.open('wb') as log, subprocess.Popen(command, env=environment, stdin=subprocess.PIPE,
                                                     stdout=log, stderr=log) as guest:
        try:
            _, screenshot = wait_for_frame(guest, frame, (('Photos Albums screen', shows_empty_albums),), 160, log_path)
            (output / 'albums.png').write_bytes(screenshot)
            contents = log_path.read_bytes()
            if not all(line in contents for line in (b'original checkpointd generated the guest device cache',
                                                     b'original assetsd registered its Photos services')):
                raise RuntimeError(f'Original checkpointd or assetsd did not complete Photos startup ({log_path})')
            time.sleep(3)
            tap(guest, log_path, 23, 42)
            _, screenshot = wait_for_frame(guest, frame, (('settled New Album dialog and keyboard', shows_new_album),),
                                           45, log_path)
            (output / 'new-album.png').write_bytes(screenshot)
            tap(guest, log_path, 16, 295)
            _, screenshot = wait_for_frame(guest, frame, (('typed New Album title', shows_typed_title),), 30, log_path)
            (output / 'typed-title.png').write_bytes(screenshot)
            tap(guest, log_path, 96, 196)
            _, screenshot = wait_for_frame(guest, frame, (('Albums screen after Cancel', shows_empty_albums),), 30,
                                           log_path)
            (output / 'returned-to-albums.png').write_bytes(screenshot)
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    guest.kill()
                    guest.wait()
    if guest.returncode != 0:
        raise RuntimeError(f'Photos or assetsd failed before the guest session could close ({log_path})')
    print('PASS: original Photos entered text with its software keyboard and returned to Albums after Cancel', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path, help='run an installed PortQuarry launcher')
    args = parser.parse_args()
    check(args.root, args.output, executable=args.executable)
