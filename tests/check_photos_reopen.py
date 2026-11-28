# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Reopen a saved album in the original iOS 6 Photos app."""
import argparse
import subprocess
import sys
import time
from pathlib import Path

from check_photos import saved_album_title, tap
from check_settings_frame import status_bar_visible
from check_springboard_home import matching_pixels, wait_for_frame


def shows_saved_album(pixels):
    return (status_bar_visible(pixels)
            and matching_pixels(pixels, (120, 265, 195, 330),
                                lambda r, g, b: max(r, g, b) < 80) >= 250
            and matching_pixels(pixels, (122, 160, 365, 230),
                                lambda r, g, b: max(r, g, b) < 80) >= 1_400)


def check(root, data_dir, output, *, executable=None):
    assert saved_album_title(data_dir, 'Q', persistent=True), 'saved Q album is missing from the guest database'
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    log_path = output / 'photos.log'
    frame.unlink(missing_ok=True)
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command = [*runner, '--root', root, '--system-app', 'com.apple.mobileslideshow',
               '--data-dir', data_dir, '--frame', frame, '--input-stdin', '--trace', '--timeout', '180']
    with log_path.open('wb') as log, subprocess.Popen(command, stdin=subprocess.PIPE,
                                                    stdout=log, stderr=log) as guest:
        try:
            _, screenshot = wait_for_frame(guest, frame, (('saved Q album', shows_saved_album),), 150, log_path)
            (output / 'saved-album-list.png').write_bytes(screenshot)
            tap(guest, log_path, 90, 147)
            # The pressed row is highlighted before the navigation animation.
            time.sleep(2)
            _, screenshot = wait_for_frame(
                guest, frame,
                (('opened saved Q album', lambda pixels: status_bar_visible(pixels)
                  and not shows_saved_album(pixels)
                  and matching_pixels(pixels, (0, 42, 120, 128),
                                      lambda r, g, b: max(r, g, b) < 60) >= 250),),
                35, log_path)
            (output / 'opened-album.png').write_bytes(screenshot)
        finally:
            if guest.poll() is None:
                guest.terminate()
                guest.wait(timeout=8)
    assert saved_album_title(data_dir, 'Q', persistent=True)
    print('PASS: original Photos reopened the saved Q album', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    check(args.root, args.data_dir, args.output, executable=args.executable)
