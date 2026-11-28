# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Create an album, restart original iOS 6 Photos, and open that saved album."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from check_photos import check as create_album
from check_photos_reopen import check as reopen_album


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='guest-device-', dir=args.output) as directory:
        data_dir = Path(directory)
        create_album(args.root, args.output / 'first-launch', executable=args.executable, data_dir=data_dir)
        reopen_album(args.root, data_dir, args.output / 'second-launch', executable=args.executable)
