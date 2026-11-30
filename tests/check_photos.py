# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify original iOS 6 Photos against its live guest assetsd."""
import argparse
from contextlib import closing
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from check_settings_frame import ROW_SIZE, decode_retina_frame, status_bar_visible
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


def shows_album_dialog_transition(pixels):
    # The dialog can render for tens of seconds at an intermediate scale. Its
    # blue header is absent from the Albums screen, even when the title field
    # has not reached the rest position required by shows_new_album().
    navy = matching_pixels(pixels, (35, 160, 605, 253), lambda r, g, b: r < 30 and g < 45 and b > g + 20)
    field = matching_pixels(pixels, (65, 268, 575, 317), lambda r, g, b: min(r, g, b) > 205)
    return navy >= 8_000 and field >= 20_000


def shows_typed_title(pixels):
    # The native text replaces a light gray placeholder and enables the Save button.
    return (shows_new_album(pixels)
            and matching_pixels(pixels, (76, 276, 156, 308), lambda r, g, b: max(r, g, b) < 95) >= 100
            and matching_pixels(pixels, (407, 377, 510, 415), lambda r, g, b: min(r, g, b) > 220) >= 500)


def tap(guest, log_path, x, y, *, wait_for_up=True, timeout=TOUCH_TIMEOUT):
    # Let UIKit receive the down event before sending up. A busy run loop can
    # hold both phases of a host-timed click until the same native receive batch.
    with log_path.open('rb') as trace:
        trace.seek(0, 2)
        for phase in ('down', 'up'):
            input_event(guest, f'touch {phase} {x} {y}')
            if phase == 'up' and not wait_for_up:
                break
            deadline = time.monotonic() + timeout
            while guest.poll() is None and time.monotonic() < deadline:
                if any(line.startswith(TOUCH_RECEIVED) for line in trace):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError(f'Photos did not receive touch {phase} at ({x}, {y}) '
                                   f'(guest exit {guest.poll()}, log {log_path})')
            if phase == 'down':
                time.sleep(0.25)


def saved_album_title(data_directory, title, *, persistent=False):
    databases = ([data_directory.resolve() / 'private/var/mobile/Media/PhotoData/Photos.sqlite'] if persistent else
                 list(data_directory.glob('portquarry-fs-*/private/var/mobile/Media/PhotoData/Photos.sqlite')))
    if len(databases) != 1:
        return False
    try:
        with closing(sqlite3.connect(f'{databases[0].as_uri()}?mode=ro', uri=True, timeout=1)) as database:
            return database.execute('SELECT COUNT(*) FROM ZGENERICALBUM WHERE ZKIND = 2 AND ZTITLE = ?',
                                    (title,)).fetchone()[0] == 1
    except sqlite3.DatabaseError:
        # The original assetsd can be committing its first database transaction.
        return False


def check(root, output, *, executable=None, environment=None, data_dir=None, cancel_reopen=False):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    frame.unlink(missing_ok=True)
    log_path = output / 'photos.log'
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command = [*runner, '--root', root, '--system-app', 'com.apple.mobileslideshow', '--frame', frame,
               '--input-stdin', '--trace', '--timeout', '300']
    if data_dir is not None:
        command.extend(['--data-dir', data_dir])
    with TemporaryDirectory(prefix='guest-data-', dir=output) as data, log_path.open('wb') as log:
        guest_environment = dict(os.environ if environment is None else environment, TMPDIR=data)
        guest = subprocess.Popen(command, env=guest_environment, stdin=subprocess.PIPE,
                                 stdout=log, stderr=log)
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
            if cancel_reopen:
                tap(guest, log_path, 90, 196)
                _, screenshot = wait_for_frame(guest, frame, (('Albums screen after Cancel', shows_empty_albums),),
                                               30, log_path)
                (output / 'cancelled-album.png').write_bytes(screenshot)
                # A single Plus tap should work after the alert has fully disappeared.
                time.sleep(5)
                tap(guest, log_path, 23, 42)
                try:
                    _, screenshot = wait_for_frame(
                        guest, frame, (('New Album dialog reopened after Cancel', shows_new_album),), 25, log_path)
                except RuntimeError as first_tap_error:
                    first_frame = frame.read_bytes()
                    if shows_album_dialog_transition(decode_retina_frame(first_frame)):
                        (output / 'first-plus-stuck-transition.png').write_bytes(first_frame)
                        raise RuntimeError('Photos reopened New Album on one Plus tap, but its animation did not settle') \
                            from first_tap_error
                    (output / 'first-plus-ignored.png').write_bytes(first_frame)
                    tap(guest, log_path, 23, 42)
                    _, recovered = wait_for_frame(
                        guest, frame, (('New Album dialog after a second Plus tap', shows_new_album),), 45, log_path)
                    (output / 'second-plus-recovered.png').write_bytes(recovered)
                    raise RuntimeError('Photos needed two Plus taps after Cancel') from first_tap_error
                (output / 'reopened-new-album.png').write_bytes(screenshot)
            time.sleep(2)
            tap(guest, log_path, 16, 295)
            _, screenshot = wait_for_frame(guest, frame, (('typed New Album title', shows_typed_title),), 30, log_path)
            (output / 'typed-title.png').write_bytes(screenshot)
            # The framebuffer can show the enabled button before UIKit finishes
            # processing the key-up event that committed the title.
            time.sleep(1)
            # The Save action can synchronously wait for assetsd after the up
            # event enters GraphicsServices. The database commit is the useful
            # completion signal; a second Mach receive is not guaranteed.
            tap(guest, log_path, 221, 196, wait_for_up=False)
            deadline = time.monotonic() + 35
            while guest.poll() is None and time.monotonic() < deadline:
                if saved_album_title(Path(data_dir) if data_dir is not None else Path(data), 'Q',
                                     persistent=data_dir is not None):
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError(f'Original Photos did not save the Q album in its guest database ({log_path})')
            _, screenshot = wait_for_frame(guest, frame, (('Albums screen after Save', shows_empty_albums),), 25,
                                           log_path)
            (output / 'saved-album.png').write_bytes(screenshot)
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
    print('PASS: original Photos entered native keyboard text and saved an album in its database', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path, help='run this PortQuarry executable instead of the sources')
    parser.add_argument('--data-dir', type=Path, help='keep the guest Photos library after the test')
    parser.add_argument('--cancel-reopen', action='store_true', help='also require one-tap reopening after Cancel')
    args = parser.parse_args()
    check(args.root, args.output, executable=args.executable, data_dir=args.data_dir,
          cancel_reopen=args.cancel_reopen)
