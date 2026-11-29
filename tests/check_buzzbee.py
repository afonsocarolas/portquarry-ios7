"""Build BuzzBee from source and play it in the original iOS 6.

Usage: check_buzzbee.py --root FIRMWARE [--output DIRECTORY]

The game flies by itself (BUZZBEE_AUTOPLAY=1) and must pass ten pillars; then a second run takes
taps from the host, and the bee that is left to fall must end the game.
"""
import argparse
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def run_logged(root, app, frame, seconds, *extra, taps=0):
    """The session's output. `taps` quick touches arrive once the game has had time to start."""
    command = [sys.executable, str(REPO / 'system_app.py'), '--root', str(root), '--frame', str(frame), '--app', str(app),
               '--host-gles1', '--timeout', str(seconds), *extra]
    with tempfile.TemporaryFile('w+') as output:
        # The session ends at its time limit with a non-zero status: the game never quits by itself.
        session = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT, text=True)
        if taps:
            time.sleep(8)
            for _ in range(taps):
                session.stdin.write('touch down 160 240\n')
                session.stdin.flush()
                time.sleep(0.1)
                session.stdin.write('touch up 160 240\n')
                session.stdin.flush()
                time.sleep(0.35)
        session.stdin.close()
        session.wait(timeout=seconds + 120)
        output.seek(0)
        return output.read()


def pixel(png, x, y):
    """One RGB pixel of a PNG that display_frame wrote (8-bit RGB or RGBA, filter 0 or 1 rows)."""
    data = png.read_bytes()
    width, height = int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    channels = {2: 3, 6: 4}[data[25]]
    chunks, offset = b'', 8
    while offset < len(data):
        length = int.from_bytes(data[offset:offset + 4], 'big')
        if data[offset + 4:offset + 8] == b'IDAT':
            chunks += data[offset + 8:offset + 8 + length]
        offset += 12 + length
    raw = zlib.decompress(chunks)
    stride = 1 + width * channels
    previous = bytearray(width * channels)
    for row in range(height):
        line = bytearray(raw[row * stride + 1:(row + 1) * stride])
        kind = raw[row * stride]
        for index in range(len(line)):
            left = line[index - channels] if index >= channels else 0
            up = previous[index]
            if kind == 1:
                line[index] = (line[index] + left) & 255
            elif kind == 2:
                line[index] = (line[index] + up) & 255
            elif kind == 3:
                line[index] = (line[index] + (left + up) // 2) & 255
            elif kind == 4:
                corner = previous[index - channels] if index >= channels else 0
                estimate = left + up - corner
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                line[index] = (line[index] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        if row == y:
            return tuple(line[x * channels:x * channels + 3])
        previous = line
    raise ValueError('row outside the frame')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=REPO / 'build' / 'buzzbee')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = args.output / 'BuzzBee.ipa'
    subprocess.run(['/bin/sh', str(REPO / 'games' / 'buzzbee' / 'build.sh'), str(app)], check=True, capture_output=True)
    print(f'PASS: BuzzBee built from source ({app.stat().st_size} bytes)')

    frame = args.output / 'autoplay.png'
    log = run_logged(args.root, app, frame, 45, '--guest-env', 'BUZZBEE_AUTOPLAY=1')
    if 'BuzzBee: score 10' not in log:
        scores = [line for line in log.splitlines() if 'BuzzBee:' in line]
        raise AssertionError(f'BuzzBee did not pass ten pillars by itself: {scores[-3:] or log[-1500:]}')
    # The meadow's grass sits just below the line the bee must not touch.
    grass = pixel(frame, 300, 2 * 404 + 12)
    if not (grass[1] > 150 and grass[1] > grass[0] + 40 and grass[1] > grass[2] + 60):
        raise AssertionError(f'the last frame does not show the meadow: {grass}')
    print('PASS: BuzzBee flew through ten pillars by itself and drew the meadow')

    frame = args.output / 'over.png'
    log = run_logged(args.root, app, frame, 25, '--input-stdin', taps=3)
    if 'BuzzBee: game over with 0' not in log:
        raise AssertionError(f'host taps did not start a game that ends: {log[-1500:]}')
    print('PASS: taps from the host started a game, and the falling bee ended it')


if __name__ == '__main__':
    main()
