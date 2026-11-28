# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify original iOS 6 Photos against its live guest assetsd."""
import argparse
import subprocess
import sys
from pathlib import Path

from check_settings_frame import status_bar_visible
from check_springboard_home import matching_pixels, wait_for_frame


def shows_empty_albums(pixels):
    return (status_bar_visible(pixels)
            and matching_pixels(pixels, (235, 57, 405, 102), lambda r, g, b: min(r, g, b) > 220) >= 1_000
            and matching_pixels(pixels, (12, 55, 75, 112), lambda r, g, b: min(r, g, b) > 220) >= 180
            and matching_pixels(pixels, (61, 350, 240, 545), lambda r, g, b: 185 < r < 220 and b > g + 4 > r) >= 8_000
            and matching_pixels(pixels, (145, 657, 495, 708),
                                lambda r, g, b: 105 < r < 140 and 115 < g < 160 and 130 < b < 170) >= 1_500)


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
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    guest.kill()
                    guest.wait()
    print('PASS: original iOS 6 Photos drew its empty Albums screen with live assetsd', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path, help='run an installed PortQuarry launcher')
    args = parser.parse_args()
    check(args.root, args.output, executable=args.executable)
