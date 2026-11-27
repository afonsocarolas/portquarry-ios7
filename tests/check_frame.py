"""Verify pixels drawn by the original iOS CoreGraphics."""
import sys
from pathlib import Path

WIDTH = 320
HEIGHT = 192
HEADER = b'P6\n320 192\n255\n'

data = Path(sys.argv[1]).read_bytes()
if not data.startswith(HEADER) or len(data) != len(HEADER) + WIDTH * HEIGHT * 3:
    sys.exit('Expected a complete 320 x 192 RGB frame')

for x, y, expected in (
    (10, 10, (13, 26, 38)),
    (88, 129, (56, 179, 184)),
    (232, 61, (227, 120, 74)),
    (160, 95, (237, 197, 120)),
):
    offset = len(HEADER) + (y * WIDTH + x) * 3
    pixel = tuple(data[offset:offset + 3])
    if any(abs(actual - reference) > 2 for actual, reference in zip(pixel, expected)):
        sys.exit(f'Unexpected pixel at ({x}, {y}): expected {expected}, found {pixel}')
print('PASS: firmware CoreGraphics rendered the expected pixels')
