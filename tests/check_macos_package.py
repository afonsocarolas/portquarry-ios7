"""Install the disk image into a temporary Applications folder and run the app."""
import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from check_safari_http import check as check_safari
from check_settings_frame import check as check_settings_frame
from check_springboard_home import check as check_home

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_firmware import open_firmware


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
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
        metadata = plistlib.loads((contents / 'Info.plist').read_bytes())
        if metadata['CFBundleExecutable'] != 'PortQuarryLauncher':
            raise ValueError('The bundle does not use the native Finder launcher.')
        executable = contents / 'MacOS' / metadata['CFBundleExecutable']
        subprocess.run([executable, '--package-check'], env=env, cwd=home, check=True, timeout=30)
        if args.ios6_root:
            with open_firmware(args.ios6_root) as firmware:
                args.output.mkdir(parents=True, exist_ok=True)
                output = Path(mkdtemp(prefix='run-', dir=args.output.resolve()))
                print(f'Firmware smoke evidence: {output}', flush=True)
                frame = output / 'settings.png'
                settings_log = output / 'settings.log'
                with settings_log.open('wb') as log:
                    result = subprocess.run([executable, '--system-app', '--root', firmware, '--frame', frame,
                                             '--timeout', '100', '--stop-on-frame'], env=env, cwd=home,
                                            stdout=log, stderr=subprocess.STDOUT, timeout=105)
                if result.returncode != 0:
                    raise RuntimeError(f'Installed Settings exited {result.returncode} ({settings_log})\n'
                                       + settings_log.read_text(errors='replace')[-3000:])
                check_settings_frame(frame)
                print('PASS: installed app rendered the original iOS 6 Settings frame', flush=True)
                check_safari(firmware, executable, environment=env, diagnostics=output / 'Safari')
                check_home(firmware, output / 'Home Screen', executable=executable, environment=env)
            if args.ios6_root.is_file() and firmware.exists():
                raise ValueError('The iOS firmware image did not detach.')


if __name__ == '__main__':
    main()
