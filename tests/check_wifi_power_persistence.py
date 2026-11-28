# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Check that the original iOS 6 Wi-Fi switch survives app relaunches."""
import argparse
import subprocess
import sys
import time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from check_photos import tap as tap_acknowledged
from check_settings_frame import ROW_SIZE
from check_settings_wifi import host_network_visible, switch_enabled, wait_for, wifi_screen
from check_safari_http import check as check_safari_http


def settings(root, data_dir, output, *, initially_on, turn_on, executable=None):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    log_path = output / 'guest.log'
    command = ([executable, '--system-app'] if executable else
               [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command += ['--root', root, '--frame', frame, '--input-stdin', '--network', '--trace',
                '--timeout', '180', '--data-dir', data_dir]
    with log_path.open('wb') as log, subprocess.Popen(command, stdin=subprocess.PIPE,
                                                       stdout=log, stderr=log) as guest:
        try:
            wait_for(guest, frame, lambda pixels: pixels[282 * ROW_SIZE + 1 + 400 * 3] > 235,
                     'Settings root', 110)
            time.sleep(8)
            tap_acknowledged(guest, log_path, 90, 141, timeout=55)
            wait_for(guest, frame,
                     lambda pixels: wifi_screen(pixels) and switch_enabled(pixels) == initially_on
                     and host_network_visible(pixels) == initially_on,
                     f'Wi-Fi initially {initially_on}', 60)
            copyfile(frame, output / 'initial.png')
            if turn_on is not None and turn_on != initially_on:
                time.sleep(3)
                tap_acknowledged(guest, log_path, 258, 97, timeout=55)
                wait_for(guest, frame,
                         lambda pixels: wifi_screen(pixels) and switch_enabled(pixels) == turn_on
                         and host_network_visible(pixels) == turn_on
                         and f'MobileWiFi virtual route power {"on" if turn_on else "off"}'.encode()
                         in log_path.read_bytes(),
                         f'Wi-Fi changed to {turn_on}', 55)
                copyfile(frame, output / 'changed.png')
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    guest.kill()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='guest-device-', dir=args.output) as directory:
        data_dir = Path(directory)
        settings(args.root, data_dir, args.output / 'first-launch', initially_on=True,
                 turn_on=False, executable=args.executable)
        settings(args.root, data_dir, args.output / 'second-launch', initially_on=False,
                 turn_on=True, executable=args.executable)
        settings(args.root, data_dir, args.output / 'third-launch', initially_on=True,
                 turn_on=None, executable=args.executable)
        check_safari_http(args.root, args.executable, diagnostics=args.output / 'safari',
                          data_dir=data_dir)
    print('PASS: original iOS 6 Wi-Fi OFF and restored ON survived separate launches; Safari reached HTTP')
