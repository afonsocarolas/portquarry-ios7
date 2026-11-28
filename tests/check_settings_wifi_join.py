# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Verify the original iOS 6 Wi-Fi pane finishes virtual route association."""

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from check_settings_wifi import (ROW_SIZE, host_network_visible, tap, wait_for,
                                 wifi_screen)
from check_settings_frame import read_retina_frame


def selected_host_route(pixels):
    # A stock blue check mark appears to the left of the network name.
    blue_ink = 0
    for y in range(355, 385):
        row = y * ROW_SIZE + 1
        for x in range(30, 65):
            red, green, blue = pixels[row + x * 3:row + x * 3 + 3]
            blue_ink += blue > red + 15 and blue > green + 8 and red < 120
    return blue_ink > 100


def check(root, output, *, data_dir=None, executable=None):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    frame.unlink(missing_ok=True)
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command = [*runner, '--root', root, '--frame', frame, '--input-stdin',
               '--network', '--experimental-configd', '--trace', '--timeout', '360']
    if data_dir is not None:
        command.extend(['--data-dir', data_dir])
    log_path = output / 'guest.log'
    with log_path.open('wb') as log, subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=log, stderr=log) as guest:
        try:
            wait_for(guest, frame,
                     lambda pixels: pixels[282 * ROW_SIZE + 1 + 400 * 3] > 235,
                     'Settings root', 110)
            time.sleep(5)
            tap(guest, 90, 141)
            wait_for(guest, frame,
                     lambda pixels: wifi_screen(pixels) and host_network_visible(pixels),
                     'virtual Wi-Fi network row', 100)
            shutil.copyfile(frame, output / 'before.png')
            assert not selected_host_route(read_retina_frame(frame))
            for _ in range(3):
                tap(guest, 120, 185)
                deadline = time.monotonic() + 12
                while guest.poll() is None and time.monotonic() < deadline:
                    if b'MobileWiFi joined PortQuarry Host' in log_path.read_bytes():
                        break
                    time.sleep(.3)
                if b'MobileWiFi joined PortQuarry Host' in log_path.read_bytes():
                    break
            else:
                raise RuntimeError('original WiFiManager did not associate with the virtual route')
            wait_for(guest, frame, selected_host_route, 'original Wi-Fi connection check mark', 100)
            shutil.copyfile(frame, output / 'connected.png')
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    guest.kill()
    print('PASS: original iOS 6 Settings associated and showed a Wi-Fi check mark')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    check(args.root, args.output, data_dir=args.data_dir, executable=args.executable)
