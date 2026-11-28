# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Launch the original iOS 6 Photos icon from the original Home screen."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from check_photos import shows_empty_albums
from check_safari_from_home import HomeSafariSmoke
from check_settings_frame import decode_retina_frame
from check_springboard_home import shows_home, shows_lock


class HomePhotosSmoke(HomeSafariSmoke):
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
        yield from self.tap((200, 65))

        def photos():
            frames = tuple(self.app_directory.glob('*.png'))
            if not frames:
                return None
            return self.display(max(frames, key=lambda path: int(path.stem)), 'Photos', shows_empty_albums)

        screenshot = yield from self.wait('Photos Albums launched from its Home icon', photos, 180)
        (self.output / 'photos.png').write_bytes(screenshot)
        print('PASS: original Home launched original iOS 6 Photos', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='guest-device-', dir=args.output) as directory:
        HomePhotosSmoke(args.output / 'home').check(args.root, args.executable, data_dir=Path(directory))
