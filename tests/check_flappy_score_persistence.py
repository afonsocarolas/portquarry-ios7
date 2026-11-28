"""Verify that original Flappy Bird reloads and displays a saved best score."""
import argparse
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from check_flappy_bird import check as play_round
from check_settings_frame import ROW_SIZE, read_retina_frame
from check_springboard_home import matching_pixels


def best_score_is_seven(pixels):
    def color(x, y):
        offset = y * ROW_SIZE + 1 + x * 3
        return pixels[offset:offset + 3]

    panel_top = next((y for y in range(300, 500)
                      if (lambda r, g, b: r > 190 and g > 180 and 90 < b < 190)(*color(100, y))), None)
    if panel_top is None:
        return False
    # The 7 sprite has a clear left side below its top bar; the 0 sprite has a
    # dark left border there. Measure relative to the animated panel position.
    left = matching_pixels(pixels, (490, panel_top + 183, 500, panel_top + 200),
                           lambda r, g, b: max(r, g, b) < 80)
    middle = matching_pixels(pixels, (500, panel_top + 183, 510, panel_top + 200),
                             lambda r, g, b: max(r, g, b) < 80)
    return left < 15 and middle > 50


def check(root, app, output, executable):
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='flappy-device-', dir=output) as directory:
        data_dir = Path(directory)
        play_round(root, app, output / 'first-launch', executable, data_dir=data_dir, restart=False)
        scores = list(data_dir.glob('private/var/mobile/Applications/*/Documents/score.dat'))
        assert len(scores) == 1 and scores[0].stat().st_size == 8, 'original Flappy Bird score file is missing'
        scores[0].write_bytes(struct.pack('<II', 7, 1))
        play_round(root, app, output / 'second-launch', executable, data_dir=data_dir, restart=False)
        assert best_score_is_seven(read_retina_frame(output / 'second-launch/game-over.png'))
        assert struct.unpack('<II', scores[0].read_bytes())[0] == 7
    print('PASS: original Flappy Bird displayed and retained saved best score 7', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--app', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--executable', type=Path)
    args = parser.parse_args()
    check(args.root, args.app, args.output, args.executable)
