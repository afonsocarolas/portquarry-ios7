# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Launch the original iOS 6 Safari icon from the original Home screen."""
import argparse
from pathlib import Path

from check_settings_frame import decode_retina_frame, status_bar_visible
from check_settings_from_home import WindowSmoke
from check_springboard_home import shows_home, shows_lock


class HomeSafariSmoke(WindowSmoke):
    def exercise(self):
        home_title = 'iOS 6.0 · 10A403'
        lock = lambda: self.display(self.frame, home_title, shows_lock)
        home = lambda: self.display(self.frame, home_title, shows_home)
        first = yield from self.wait('original SpringBoard', lambda: lock() or home(), 270)
        if shows_lock(decode_retina_frame(first)):
            yield 4000
            yield from self.unlock()
            yield from self.wait('unlocked Home', home, 90)
        else:
            yield 12000
        yield 12000
        yield from self.tap((200, 430))

        def safari():
            frame = next(self.app_directory.glob('*.png'), None)
            return self.display(frame, 'Safari', status_bar_visible) if frame is not None else None

        screenshot = yield from self.wait('Safari launched from its Home icon', safari, 150)
        (self.output / 'safari.png').write_bytes(screenshot)
        print('PASS: original Home launched original iOS 6 Safari', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    HomeSafariSmoke(args.output).check(args.root, args.executable)
