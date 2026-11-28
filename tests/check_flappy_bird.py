# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Play and restart a round from a locally provided iOS Flappy Bird 1.2 IPA."""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from check_springboard_home import input_event, matching_pixels, wait_for_frame


def white(red, green, blue):
    return min(red, green, blue) > 220 and max(red, green, blue) - min(red, green, blue) < 20


def green_letters(red, green, blue):
    return green > 145 and green > red + 40 and green > blue + 35


def ready_letters(pixels):
    return matching_pixels(pixels, (116, 246, 515, 332), green_letters)


def shows_menu(pixels):
    arrow = matching_pixels(pixels, (138, 696, 213, 762),
                            lambda r, g, b: g > r + 45 and g > b + 35 and r < 100)
    return arrow > 500 and matching_pixels(pixels, (125, 251, 515, 333), white) > 10_000


def shows_ready(pixels):
    tap_label = matching_pixels(pixels, (190, 548, 281, 588),
                                lambda r, g, b: r > 170 and r > g + 70 and r > b + 60)
    return tap_label > 800 and ready_letters(pixels) > 10_000


def shows_game_over(pixels):
    title = matching_pixels(pixels, (114, 211, 527, 296),
                            lambda r, g, b: r > 190 and 95 < g < 195 and b < 120 and r > g + 40)
    score = matching_pixels(pixels, (179, 375, 444, 535),
                            lambda r, g, b: r > 190 and g > 180 and 85 < b < 185 and r > b + 40)
    return title > 9_000 and score > 20_000


def shows_flight(pixels):
    bird = matching_pixels(pixels, (156, 136, 246, 770),
                           lambda r, g, b: r > 160 and 40 < g < 180 and b < 105 and r > g + 45)
    return bird > 300 and ready_letters(pixels) < 600 and not shows_menu(pixels) and not shows_game_over(pixels)


def tap(guest, x, y, hold=0.4):
    input_event(guest, f'touch down {x} {y}')
    time.sleep(hold)
    input_event(guest, f'touch up {x} {y}')


def check(root, app, output, executable, *, data_dir=None, restart=True):
    output.mkdir(parents=True, exist_ok=True)
    frame = output / 'live.png'
    log_path = output / 'guest.log'
    for image in ('live', 'menu', 'ready', 'flight', 'game-over', 'restart'):
        (output / f'{image}.png').unlink(missing_ok=True)
    runner = ([executable, '--system-app'] if executable else
              [sys.executable, Path(__file__).resolve().parents[1] / 'system_app.py'])
    command = [*runner, '--root', root, '--app', app, '--frame', frame,
               '--host-gles', '--host-openal', '--input-stdin', '--timeout', '380']
    if data_dir is not None:
        command.extend(['--data-dir', data_dir])
    with log_path.open('wb') as log, subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=log) as guest:
        def capture(name, matches, timeout):
            _, screenshot = wait_for_frame(guest, frame, ((f'Flappy Bird {name}', matches),), timeout, log_path)
            (output / f'{name}.png').write_bytes(screenshot)

        try:
            capture('menu', shows_menu, 175)
            tap(guest, 87, 366)
            capture('ready', shows_ready, 45)
            for _ in range(4):
                tap(guest, 150, 219, hold=0.2)
                time.sleep(0.4)
            capture('flight', shows_flight, 24)
            capture('game-over', shows_game_over, 60)
            if restart:
                time.sleep(2)
                tap(guest, 87, 366)
                capture('restart', shows_ready, 45)
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    guest.kill()
                    guest.wait()
    if data_dir is not None:
        state = json.loads((data_dir.resolve() / '.portquarry-state.json').read_text())
        assert state['app_bundles'], 'the installed app bundle lost its read-only state on shutdown'
    print('PASS: original Flappy Bird entered flight and game over'
          + (', then a new round' if restart else ''))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--executable', type=Path)
    parser.add_argument('--data-dir', type=Path)
    args = parser.parse_args()
    check(args.root, args.app, args.output, args.executable, data_dir=args.data_dir)
