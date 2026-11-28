# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Save Wi-Fi OFF from the original Home screen and reopen Settings standalone."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from check_settings_from_home import WindowSmoke
from check_wifi_power_persistence import settings


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='guest-device-', dir=args.output) as directory:
        data_dir = Path(directory)
        WindowSmoke(args.output / 'home').check(args.root, args.executable, data_dir=data_dir)
        settings(args.root, data_dir, args.output / 'standalone', initially_on=False,
                 turn_on=None, executable=args.executable)
    print('PASS: Home-launched Settings saved Wi-Fi OFF for standalone Settings')
