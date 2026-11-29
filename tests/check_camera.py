"""Open the original iOS 6 Camera, see the host's picture in its viewfinder and take a photograph.

Usage: check_camera.py --root FIRMWARE [--output DIRECTORY]

Runs on the interpreter (PYTHONPATH=cpu/python). The host has no camera here, so the
viewfinder shows the built-in colour bars.
"""
import argparse
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from check_settings_frame import ROW_SIZE, decode_retina_frame

SHUTTER = (160, 455)


def shows_bars(pixels):
    """Saturated colours across the viewfinder, with the app's dark control bar under it."""
    vivid = 0
    for y in range(200, 800, 40):
        row = y * ROW_SIZE + 1
        for x in range(20, 620, 20):
            red, green, blue = pixels[row + 3 * x:row + 3 * x + 3]
            vivid += max(red, green, blue) > 200 and min(red, green, blue) < 60
    row = 900 * ROW_SIZE + 1
    bar = sum(max(pixels[row + 3 * x:row + 3 * x + 3]) < 90 for x in (20, 200, 440, 620))
    return vivid > 200 and bar >= 3


def assets(data):
    database = data / 'private/var/mobile/Media/PhotoData/Photos.sqlite'
    if not database.is_file():
        return 0
    try:
        with closing(sqlite3.connect(f'{database.as_uri()}?mode=ro', uri=True, timeout=1)) as library:
            return library.execute('SELECT COUNT(*) FROM ZGENERICASSET').fetchone()[0]
    except sqlite3.DatabaseError:
        return 0  # the daemon can be in the middle of its transaction


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('build/ios6-camera'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    frame = args.output / 'live.png'
    frame.unlink(missing_ok=True)
    runner = Path(__file__).resolve().parents[1] / 'system_app.py'
    with tempfile.TemporaryDirectory(prefix='portquarry-camera-') as data, (args.output / 'guest.log').open('wb') as log:
        data = Path(data)
        with subprocess.Popen([sys.executable, runner, '--root', args.root, '--frame', frame, '--input-stdin',
                               '--system-app', 'com.apple.camera', '--data-dir', data, '--timeout', '200'],
                              stdin=subprocess.PIPE, stdout=log, stderr=log) as guest:
            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and guest.poll() is None:
                    if frame.exists() and shows_bars(decode_retina_frame(frame.read_bytes())):
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError(f'the Camera viewfinder never showed the host picture (guest exit {guest.poll()})')
                (args.output / 'viewfinder.png').write_bytes(frame.read_bytes())
                print('PASS: the original Camera opened its iris on the host picture', flush=True)
                time.sleep(2)
                for phase in ('down', 'up'):
                    guest.stdin.write(f'touch {phase} {SHUTTER[0]} {SHUTTER[1]}\n'.encode())
                    guest.stdin.flush()
                    time.sleep(0.3)
                deadline = time.monotonic() + 90
                pictures = []
                while time.monotonic() < deadline and guest.poll() is None:
                    pictures = sorted((data / 'private/var/mobile/Media/DCIM/100APPLE').glob('IMG_*.JPG'))
                    if pictures and assets(data) == 1:
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError(f'no photograph reached the library (files {pictures}, guest exit {guest.poll()})')
                picture = pictures[0].read_bytes()
                if picture[:3] != b'\xff\xd8\xff' or len(picture) < 4000:
                    raise RuntimeError('the saved photograph is not a JPEG file')
                (args.output / 'IMG_0001.JPG').write_bytes(picture)
                # The app and its daemon must both still be running after the save.
                time.sleep(3)
                if guest.poll() is not None:
                    raise RuntimeError(f'the Camera session ended after the photograph (exit {guest.poll()})')
            finally:
                if guest.poll() is None:
                    guest.terminate()
                    try:
                        guest.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        guest.kill()
    print('PASS: the shutter saved a JPEG to the camera roll and the photo library lists one asset')


if __name__ == '__main__':
    main()
