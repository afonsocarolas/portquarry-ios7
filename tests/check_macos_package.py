"""Install the disk image into a temporary Applications folder and run the app."""
import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from check_photos import check as check_photos
from check_safari_http import check as check_safari
from check_settings_frame import (
    check as check_settings_frame, check_battery_artwork, check_battery_percentage, read_retina_frame, status_bar_visible,
)
from check_springboard_home import check as check_home

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_firmware import open_firmware


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--ios5-root', type=Path, help='mounted 9A334 directory or prepared root DMG')
    parser.add_argument('--ios6-root', type=Path, help='mounted 10A403 directory or prepared root DMG')
    parser.add_argument('--output', type=Path, default=Path('build/macos-package-smoke'),
                        help='parent directory for guest frames and logs')
    args = parser.parse_args()

    with TemporaryDirectory(prefix='portquarry-install-', dir='/tmp') as directory:
        temporary = Path(directory)
        home = temporary / 'Clean Home'
        home.mkdir()
        env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'TMPDIR': directory, 'LC_ALL': 'en_US.UTF-8'}
        app = temporary / 'Applications' / 'PortQuarry.app'
        app.parent.mkdir()
        with open_firmware(args.image) as image:
            applications = image / 'Applications'
            if not applications.is_symlink() or os.readlink(applications) != '/Applications':
                raise ValueError('The disk image is missing its Applications shortcut.')
            subprocess.run(['/usr/bin/ditto', image / app.name, app], check=True)
        if image.exists():
            raise ValueError('The PortQuarry disk image did not detach.')

        subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', app], check=True)
        contents = app / 'Contents'
        bundled_ios6 = contents / 'Resources/Firmware/iPhone3,1_6.0_10A403-root.dmg'
        if bundled_ios6.is_file():
            print(f'Bundled iOS 6 firmware: {bundled_ios6}', flush=True)
            if args.ios6_root is None:
                args.ios6_root = bundled_ios6
        metadata = plistlib.loads((contents / 'Info.plist').read_bytes())
        if metadata['CFBundleExecutable'] != 'PortQuarryLauncher':
            raise ValueError('The bundle does not use the native Finder launcher.')
        executable = contents / 'MacOS' / metadata['CFBundleExecutable']
        subprocess.run([executable, '--package-check'], env=env, cwd=home, check=True, timeout=30)
        if args.ios5_root:
            args.output.mkdir(parents=True, exist_ok=True)
            output = Path(mkdtemp(prefix='run-ios5-', dir=args.output.resolve()))
            print(f'iOS 5 firmware smoke evidence: {output}', flush=True)
            with open_firmware(args.ios5_root) as firmware:
                check_installed_settings(executable, firmware, output, home, env)
            if args.ios5_root.is_file() and firmware.exists():
                raise ValueError('The iOS 5 firmware image did not detach.')
        if args.ios6_root:
            with open_firmware(args.ios6_root) as firmware:
                args.output.mkdir(parents=True, exist_ok=True)
                output = Path(mkdtemp(prefix='run-', dir=args.output.resolve()))
                print(f'Firmware smoke evidence: {output}', flush=True)
                battery_reference = check_installed_settings(executable, firmware, output, home, env)
                check_safari(firmware, executable, environment=env, diagnostics=output / 'Safari')
                check_home(firmware, output / 'Home Screen', executable=executable, environment=env,
                           battery_reference=battery_reference)
                check_photos(firmware, output / 'Photos', executable=executable, environment=env)
            if args.ios6_root.is_file() and firmware.exists():
                raise ValueError('The iOS firmware image did not detach.')


def check_installed_settings(executable, firmware, output, home, environment):
    frames = []
    cases = (('12', 'unplugged', False), ('73', 'unplugged', False), ('73', 'charging', False),
             ('12', 'charging', True), ('73', 'charging', True))
    for level, state, show_percentage in cases:
        flags = ['--battery-percentage'] if show_percentage else []
        suffix = '-percent' if show_percentage else ''
        frame = output / f'settings-{level}-{state}{suffix}.png'
        log_path = frame.with_suffix('.log')
        with log_path.open('wb') as log:
            result = subprocess.run([executable, '--system-app', '--root', firmware, '--frame', frame,
                                     '--battery-level', level, '--battery-state', state, *flags, '--timeout', '145',
                                     '--stop-on-frame'], env=environment, cwd=home, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=155)
        if result.returncode != 0:
            raise RuntimeError(f'Installed Settings exited {result.returncode} ({log_path})\n'
                               + log_path.read_text(errors='replace')[-3000:])
        check_settings_frame(frame)
        pixels = read_retina_frame(frame)
        if not status_bar_visible(pixels):
            raise RuntimeError(f'Installed Settings did not draw the clock and battery ({frame})')
        frames.append(pixels)
    low, medium, charging, low_text, medium_text = frames
    check_battery_artwork(low, medium, charging)
    check_battery_percentage(charging, low_text, medium_text)
    print('PASS: installed Settings rendered 12% and 73% battery fill and text, and charging artwork', flush=True)
    return medium_text


if __name__ == '__main__':
    main()
