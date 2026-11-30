# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Exercise the original iOS 6 Wi-Fi switch with guest networking enabled."""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from check_settings_frame import ROW_SIZE, read_retina_frame


def wifi_screen(pixels):
    back_button = 80 * ROW_SIZE + 1 + 55 * 3
    under_switch = 280 * ROW_SIZE + 1 + 30 * 3
    return pixels[back_button] > 230 and pixels[under_switch] < 230


def switch_enabled(pixels):
    blue = 0
    for y in range(175, 210):
        start = y * ROW_SIZE + 1
        row = pixels[start + 451 * 3:start + 544 * 3]
        blue += sum(b > r + 32 and b > g + 10 and g > r + 10
                    for r, g, b in zip(row[::3], row[1::3], row[2::3]))
    return blue > 400


def host_network_visible(pixels):
    # The right half of the original "PortQuarry Host" label occupies this
    # otherwise blank part of the first scan row.
    dark = 0
    for y in range(350, 385):
        row = y * ROW_SIZE + 1
        dark += sum(max(pixels[row + x * 3:row + x * 3 + 3]) < 100
                    for x in range(220, 380))
    return dark > 500


def tap(guest, x, y):
    guest.stdin.write(f'touch down {x} {y}\n'.encode())
    guest.stdin.flush()
    time.sleep(0.3)
    guest.stdin.write(f'touch up {x} {y}\n'.encode())
    guest.stdin.flush()


def wait_for(guest, frame, predicate, label, timeout):
    deadline = time.monotonic() + timeout
    stamp = None
    while guest.poll() is None and time.monotonic() < deadline:
        if frame.exists() and (current := frame.stat().st_mtime_ns) != stamp:
            stamp = current
            if predicate(read_retina_frame(frame)):
                return
        time.sleep(0.25)
    raise RuntimeError(f'{label} was not observed (guest exit {guest.poll()})')


def check(root, output, *, executable=None, data_dir=None, experimental_configd=False):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    frame.unlink(missing_ok=True)
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    log_path = output / 'guest.log'
    command = [*runner, '--root', root, '--frame', frame,
               '--input-stdin', '--network', '--trace', '--timeout', '360']
    if data_dir is not None:
        command.extend(['--data-dir', data_dir])
    if experimental_configd:
        command.append('--experimental-configd')
    with log_path.open('wb') as log, subprocess.Popen(
            command,
            stdin=subprocess.PIPE, stdout=log, stderr=log) as guest:
        try:
            wait_for(guest, frame, lambda pixels: pixels[282 * ROW_SIZE + 1 + 400 * 3] > 235,
                     'Settings root', 110)
            time.sleep(8)
            tap(guest, 90, 141)
            wait_for(guest, frame,
                     lambda pixels: wifi_screen(pixels) and switch_enabled(pixels)
                     and host_network_visible(pixels), 'Wi-Fi ON with host route row', 70)
            shutil.copyfile(frame, output / 'on.png')
            time.sleep(3)
            tap(guest, 258, 97)
            wait_for(guest, frame,
                     lambda pixels: wifi_screen(pixels) and not switch_enabled(pixels)
                     and not host_network_visible(pixels)
                     and b'MobileWiFi virtual route power off' in log_path.read_bytes(),
                     'Wi-Fi OFF', 55)
            shutil.copyfile(frame, output / 'off.png')
            time.sleep(8)
            tap(guest, 258, 97)
            wait_for(guest, frame,
                     lambda pixels: wifi_screen(pixels) and switch_enabled(pixels)
                     and host_network_visible(pixels)
                     and b'MobileWiFi virtual route power on' in log_path.read_bytes(),
                     'Wi-Fi restored', 55)
            shutil.copyfile(frame, output / 'restored.png')
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    guest.kill()
    print('PASS: original iOS 6 Settings showed host route and changed Wi-Fi ON → OFF → ON')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path, help='run this PortQuarry executable instead of the sources')
    parser.add_argument('--data-dir', type=Path, help='keep guest settings between launches')
    parser.add_argument('--experimental-configd', action='store_true',
                        help='exercise the original SystemConfiguration helper and dynamic store')
    args = parser.parse_args()
    check(args.root, args.output, executable=args.executable, data_dir=args.data_dir,
          experimental_configd=args.experimental_configd)
