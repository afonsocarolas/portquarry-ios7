# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Switch from Home-launched Settings to Safari on one persistent device."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from check_safari_from_home import HomeSafariSmoke
from check_settings_frame import decode_retina_frame, status_bar_visible
from check_settings_from_home import SETTINGS_ICON, WIFI_ROW
from check_settings_wifi import switch_enabled, wifi_screen
from check_springboard_home import shows_home, shows_lock
from guest_files import GuestDataVolume


class HomeSwitchSmoke(HomeSafariSmoke):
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
        yield from self.tap(SETTINGS_ICON)

        def settings(predicate):
            frames = tuple(self.app_directory.glob('*.png'))
            if not frames:
                return None
            return self.display(max(frames, key=lambda path: int(path.stem)), 'Settings', predicate)

        yield from self.wait('Settings launched by Home', lambda: settings(status_bar_visible), 105)
        yield 8000
        yield from self.tap(WIFI_ROW)
        off = lambda pixels: wifi_screen(pixels) and not switch_enabled(pixels)
        yield from self.wait('saved Wi-Fi OFF in Settings', lambda: settings(off), 80)
        self.buttons['Home'].invoke()
        yield from self.wait('Home after Settings', home, 75)
        yield 10000
        yield from self.tap((200, 430))

        def safari():
            frames = tuple(self.app_directory.glob('*.png'))
            if len(frames) < 2:
                return None
            return self.display(max(frames, key=lambda path: int(path.stem)), 'Safari', status_bar_visible)

        screenshot = yield from self.wait('Safari after Settings', safari, 150)
        (self.output / 'safari-after-settings.png').write_bytes(screenshot)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='guest-device-', dir=args.output) as directory:
        data_dir = Path(directory)
        volume = GuestDataVolume(args.root, persistent_directory=data_dir)
        volume.wifi_powered = False
        volume.close()
        HomeSwitchSmoke(args.output / 'home').check(args.root, args.executable, data_dir=data_dir)
        state = json.loads((data_dir / '.portquarry-state.json').read_text())
        assert state['wifi_powered'] is False, 'Wi-Fi OFF did not survive Settings → Safari handoff'
    print('PASS: Home switched Settings → Safari and retained Wi-Fi OFF in the shared device')
