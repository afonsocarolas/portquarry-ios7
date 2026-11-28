"""Open Settings from the original iOS 6 Home screen with every guest in one process.

Usage: check_home_session.py --root FIRMWARE [--output DIRECTORY] [--data-dir DIRECTORY]
"""
import argparse
import _thread
import os
import sys
import threading
import time
import zlib
from pathlib import Path

from check_settings_frame import HEIGHT, WIDTH, status_bar_visible
from check_settings_interactions import switch_colours
from check_springboard_home import shows_home, shows_lock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from display_frame import PNG_SIGNATURE, png_chunk  # noqa: E402
from home_session import HomeSession  # noqa: E402

SETTINGS_ICON = (274, 327)


class Screen:
    """Receives what the session shows, in the layout the frame checks expect."""

    def __init__(self):
        self.lock = threading.Lock()
        self.latest = None
        self.count = 0

    def deliver(self, pixels, width, height, stride):
        with self.lock:
            self.latest = (pixels, width, height, stride)
            self.count += 1

    def rows(self):
        with self.lock:
            if self.latest is None:
                return None
            pixels, width, height, stride = self.latest
        if (width, height) != (WIDTH, HEIGHT):
            return None
        rows = bytearray((1 + width * 3) * height)
        for y in range(height):
            source = pixels[y * stride:y * stride + 4 * width]
            start = y * (1 + width * 3) + 1
            rows[start:start + 3 * width:3] = source[2::4]
            rows[start + 1:start + 3 * width:3] = source[1::4]
            rows[start + 2:start + 3 * width:3] = source[0::4]
        return bytes(rows)

    def save(self, path, rows):
        header = png_chunk(b'IHDR', (WIDTH).to_bytes(4, 'big') + (HEIGHT).to_bytes(4, 'big') + bytes((8, 2, 0, 0, 0)))
        path.write_bytes(PNG_SIGNATURE + header + png_chunk(b'IDAT', zlib.compress(rows, 1)) + png_chunk(b'IEND', b''))


def settings_root(pixels):
    blue, background = switch_colours(pixels)
    return background > 600 and blue < 400 and status_bar_visible(pixels)


def exercise(screen, write, output, titles):
    def send(line):
        os.write(write, line.encode() + b'\n')

    def wait(label, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = screen.rows()
            if rows is not None and predicate(rows):
                print(f'PASS: displayed {label}', flush=True)
                screen.save(output / f"{label.replace(' ', '-')}.png", rows)
                return rows
            time.sleep(0.25)
        rows = screen.rows()
        if rows is not None:
            screen.save(output / 'failed.png', rows)
        raise RuntimeError(f'the session never displayed {label}')

    def tap(point):
        send(f'touch down {point[0]} {point[1]}')
        time.sleep(0.24)
        send(f'touch up {point[0]} {point[1]}')

    first = wait('original SpringBoard', lambda rows: shows_lock(rows) or shows_home(rows), 270)
    if shows_lock(first):
        time.sleep(4)
        send('touch down 50 430')
        time.sleep(0.16)
        for x in range(63, 252, 11):
            send(f'touch move {x} 430')
            time.sleep(0.11)
        time.sleep(0.6)
        send('touch up 245 430')
    wait('unlocked Home', shows_home, 90)
    time.sleep(8)
    tap(SETTINGS_ICON)
    # SpringBoard first zooms in the app's launch image; wait for the app's own frames.
    in_settings = lambda rows: bool(titles) and titles[-1] == 'Settings' and settings_root(rows)
    wait('Settings launched by its Home icon', in_settings, 120)
    time.sleep(float(os.environ.get('HOME_DELAY', '6')))
    send('home down')
    time.sleep(0.09)
    send('home up')
    wait('Home after the Home button', lambda rows: titles[-1] is None and shows_home(rows), 60)
    time.sleep(6)
    tap(SETTINGS_ICON)
    wait('Settings reopened', in_settings, 60)
    assert titles == ['Settings', None, 'Settings'], titles


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('build/ios6-home-session'))
    parser.add_argument('--data-dir', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    screen = Screen()
    titles = []
    session = HomeSession(args.root, screen.deliver, data_dir=args.data_dir, network=True, on_title=titles.append,
                          trace=bool(os.environ.get('HOME_TRACE')))
    read, write = os.pipe()
    failure = []

    def drive():
        try:
            exercise(screen, write, args.output, titles)
        except BaseException as error:  # noqa: BLE001 - reported from the main thread
            failure.append(error)
        _thread.interrupt_main()

    threading.Thread(target=drive, daemon=True).start()
    try:
        code = session.run(read)
        failure.append(RuntimeError(f'SpringBoard exited with {code} during the check'))
    except KeyboardInterrupt:
        pass
    if failure:
        raise failure[0]
    alive = [thread.name for thread in threading.enumerate() if thread.name.startswith('guest-')]
    assert not alive, f'guest threads are still running: {alive}'
    print('PASS: one process ran SpringBoard and Settings, and the Home button switched between them')


if __name__ == '__main__':
    main()
