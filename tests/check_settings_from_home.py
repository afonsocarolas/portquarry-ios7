# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Open iOS 6 Settings through the real PortQuarry window and verify app reuse."""
import argparse
import sys
import time
from pathlib import Path
from unittest.mock import patch

from check_settings_frame import ROW_SIZE, decode_retina_frame, status_bar_visible
from check_settings_interactions import switch_colours
from check_settings_wifi import switch_enabled, wifi_screen
from check_springboard_home import shows_home, shows_lock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import window


SETTINGS_ICON = (274, 327)
WIFI_ROW = (90, 141)
WIFI_SWITCH = (285, 97)
DISPLAY_POINTS = ((25, 85), (25, 140), (55, 190), (145, 140), (253, 97), (296, 350))


class WindowSmoke:
    def __init__(self, output):
        self.output = output
        self.frame = output / 'live-home.png'
        self.app_directory = None
        self.error = None
        self.completed = False

    def check(self, firmware, executable=None, *, data_dir=None):
        self.output.mkdir(parents=True, exist_ok=True)
        self.frame.unlink(missing_ok=True)
        create_tk = window.tk.Tk
        simulate = window.simulate

        def create_root():
            self.root = create_tk()
            self.root.report_callback_exception = self.callback_failed
            self.root.after(250, self.start)
            return self.root

        def run_window(args, root, profile, bundles, direct, app_directory):
            self.app_directory = app_directory
            return simulate(args, root, profile, bundles, direct, app_directory)

        command = window.portquarry_command
        if executable is not None:
            command = lambda entry, *args: [executable, f'--{entry}', *args]
        argv = ['window.py', '--root', str(firmware), '--frame', str(self.frame), '--configured',
                '--network', '--trace', '--timeout', '590']
        if data_dir is not None:
            argv.extend(['--data-dir', str(data_dir)])
        with (patch.object(window.tk, 'Tk', create_root), patch.object(window, 'simulate', run_window),
              patch.object(window, 'portquarry_command', command), patch.object(sys, 'argv', argv)):
            window.main()
        if self.error is not None:
            raise self.error
        if not self.completed:
            raise RuntimeError('The PortQuarry window closed during the app handoff')

    def callback_failed(self, _, error, _traceback):
        self.error = error
        self.root.destroy()

    def start(self):
        self.screen = next(widget for widget in self.root.winfo_children() if isinstance(widget, window.tk.Canvas))
        toolbar = next(widget for widget in self.root.winfo_children() if isinstance(widget, window.ttk.Frame))
        self.buttons = {widget.cget('text'): widget for widget in toolbar.winfo_children()
                        if isinstance(widget, window.ttk.Button)}
        self.status = next(widget.cget('textvariable') for widget in toolbar.winfo_children()
                           if isinstance(widget, window.ttk.Label))
        self.steps = self.exercise()
        self.advance()

    def advance(self):
        try:
            delay = next(self.steps)
        except StopIteration:
            self.completed = True
            self.root.destroy()
        except Exception as error:
            self.error = error
            self.root.destroy()
        else:
            self.root.after(delay, self.advance)

    def display(self, path, title, predicate):
        if str(self.root.getvar(self.status)) != title or not path.exists():
            return None
        image = self.screen.itemcget(self.screen.find_all()[0], 'image')
        if not image:
            return None
        raw = path.read_bytes()
        pixels = decode_retina_frame(raw)
        if not predicate(pixels):
            return None
        # Tk subsamples the Retina PNG. Confirm these are the pixels actually selected by the canvas.
        for x, y in DISPLAY_POINTS:
            offset = 2 * y * ROW_SIZE + 1 + 6 * x
            if tuple(self.root.tk.call(image, 'get', x, y)) != tuple(pixels[offset:offset + 3]):
                return None
        return raw

    def wait(self, label, capture, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = str(self.root.getvar(self.status))
            if status.startswith('Guest exited'):
                raise RuntimeError(f'{status} while waiting for {label}')
            if result := capture():
                print(f'PASS: displayed {label}', flush=True)
                return result
            yield 200
        raise RuntimeError(f'The PortQuarry window never displayed {label}')

    def touch(self, event, x, y):
        self.screen.event_generate(event, x=x, y=y, when='tail')

    def tap(self, point):
        self.touch('<ButtonPress-1>', *point)
        yield 240
        self.touch('<ButtonRelease-1>', *point)

    def unlock(self):
        self.touch('<ButtonPress-1>', 50, 430)
        yield 160
        for x in range(63, 252, 11):
            self.touch('<B1-Motion>', x, 430)
            yield 110
        yield 600
        self.touch('<ButtonRelease-1>', 245, 430)

    def exercise(self):
        home_title = 'iOS 6.0 · 10A403'
        lock = lambda: self.display(self.frame, home_title, shows_lock)
        home = lambda: self.display(self.frame, home_title, shows_home)
        first = yield from self.wait('original SpringBoard', lambda: lock() or home(), 270)
        if not shows_lock(decode_retina_frame(first)):
            yield 12000
            self.buttons['Power'].invoke()
            yield 8000
            self.buttons['Home'].invoke()
            first = yield from self.wait('original lock screen', lock, 55)
        (self.output / 'lock.png').write_bytes(first)
        yield 4000
        yield from self.unlock()
        (self.output / 'home.png').write_bytes((yield from self.wait('unlocked Home', home, 90)))
        yield 12000
        yield from self.tap(SETTINGS_ICON)

        def settings_root(pixels):
            blue, background = switch_colours(pixels)
            return background > 600 and blue < 400 and status_bar_visible(pixels)

        app_frame = None

        def app(predicate):
            nonlocal app_frame
            if app_frame is None:
                app_frame = next(self.app_directory.glob('*.png'), None)
            return self.display(app_frame, 'Settings', predicate) if app_frame is not None else None

        settings = yield from self.wait('Settings launched by its Home icon', lambda: app(settings_root), 105)
        (self.output / 'settings.png').write_bytes(settings)
        yield 8000
        yield from self.tap(WIFI_ROW)
        on = lambda pixels: wifi_screen(pixels) and switch_enabled(pixels)
        wifi = yield from self.wait('Settings Wi-Fi page', lambda: app(on), 80)
        (self.output / 'wifi.png').write_bytes(wifi)
        self.buttons['Home'].invoke()
        (self.output / 'returned-home.png').write_bytes((yield from self.wait('Home after Settings', home, 75)))
        yield 10000
        yield from self.tap(SETTINGS_ICON)
        resumed = yield from self.wait('reopened Settings with its previous Wi-Fi page', lambda: app(on), 80)
        (self.output / 'reopened-wifi.png').write_bytes(resumed)
        yield 3500
        yield from self.tap(WIFI_SWITCH)
        off = lambda pixels: wifi_screen(pixels) and not switch_enabled(pixels)
        changed = yield from self.wait('new input after reopening Settings', lambda: app(off), 80)
        (self.output / 'reopened-wifi-off.png').write_bytes(changed)
        # A changed frame alone does not prove that Preferences saved the setting.
        # Leave the guest running until the switch has settled before reopening it.
        yield 12000
        settled = yield from self.wait('settled Wi-Fi OFF', lambda: app(off), 15)
        (self.output / 'reopened-wifi-off-settled.png').write_bytes(settled)
        if tuple(self.app_directory.glob('*.png')) != (app_frame,):
            raise RuntimeError('Opening Settings again created a second guest application')
        print('PASS: iOS 6 Home launched, hid, and reused its original Settings child', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--executable', type=Path, help='use this packaged launcher for child guests')
    options = parser.parse_args()
    WindowSmoke(options.output).check(options.root, options.executable)
