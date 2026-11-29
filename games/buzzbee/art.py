"""BuzzBee's pixel art, drawn from shapes in this file.

Writes the texture atlas the game uploads (a C header with 256 x 256 RGBA pixels and the place of
every sprite in it), the home screen icons and the launch images. Nothing is copied from anywhere.

Usage: art.py OUTPUT_DIRECTORY BUNDLE_DIRECTORY
"""
import math
import struct
import sys
import zlib
from pathlib import Path

SIZE = 256

OUTLINE = (58, 40, 22, 255)
YELLOW = (255, 210, 63, 255)
LIGHT = (255, 238, 150, 255)
SHADE = (236, 150, 30, 255)
STRIPE = (43, 38, 40, 255)
WHITE = (255, 255, 255, 255)
CHEEK = (250, 140, 120, 255)
WING = (235, 248, 255, 215)
WING_EDGE = (120, 170, 210, 255)
HONEY = (247, 168, 35, 255)
HONEY_EDGE = (196, 112, 16, 255)
HONEY_LIGHT = (255, 204, 92, 255)
WAX = (255, 226, 130, 255)
WAX_SHADE = (232, 170, 60, 255)
GRASS = (124, 206, 76, 255)
GRASS_DARK = (78, 160, 46, 255)
GRASS_EDGE = (46, 120, 30, 255)
SOIL = (232, 200, 120, 255)
SOIL_DARK = (214, 176, 96, 255)
HILL = (152, 214, 120, 255)
HILL_EDGE = (110, 180, 90, 255)
SKY_TOP = (112, 200, 240)
SKY_BOTTOM = (206, 238, 252)

# Where each sprite sits in the atlas: x, y, width, height.
REGIONS = {
    'WHITE': (0, 0, 4, 4),
    'BEE': (8, 0, 34, 26),
    'WING_UP': (44, 0, 20, 12),
    'WING_DOWN': (66, 0, 20, 12),
    'FLOWER_PINK': (88, 0, 7, 7),
    'FLOWER_WHITE': (96, 0, 7, 7),
    'PILLAR': (0, 32, 32, 32),
    'CAP': (32, 32, 60, 12),
    'CLOUD': (96, 32, 48, 22),
    'HILLS': (0, 80, 128, 40),
    'GRASS': (128, 80, 32, 16),
    'SOIL': (160, 80, 32, 32),
}
FONT_Y = 200
FONT = {
    '0': ['01110', '10001', '10001', '10001', '10001', '10001', '01110'],
    '1': ['00100', '01100', '00100', '00100', '00100', '00100', '01110'],
    '2': ['01110', '10001', '00001', '00110', '01000', '10000', '11111'],
    '3': ['11110', '00001', '00001', '01110', '00001', '00001', '11110'],
    '4': ['00010', '00110', '01010', '10010', '11111', '00010', '00010'],
    '5': ['11111', '10000', '11110', '00001', '00001', '10001', '01110'],
    '6': ['00110', '01000', '10000', '11110', '10001', '10001', '01110'],
    '7': ['11111', '00001', '00010', '00100', '01000', '01000', '01000'],
    '8': ['01110', '10001', '10001', '01110', '10001', '10001', '01110'],
    '9': ['01110', '10001', '10001', '01111', '00001', '00010', '01100'],
    'A': ['01110', '10001', '10001', '11111', '10001', '10001', '10001'],
    'B': ['11110', '10001', '10001', '11110', '10001', '10001', '11110'],
    'C': ['01110', '10001', '10000', '10000', '10000', '10001', '01110'],
    'D': ['11110', '10001', '10001', '10001', '10001', '10001', '11110'],
    'E': ['11111', '10000', '10000', '11110', '10000', '10000', '11111'],
    'F': ['11111', '10000', '10000', '11110', '10000', '10000', '10000'],
    'G': ['01110', '10001', '10000', '10111', '10001', '10001', '01111'],
    'H': ['10001', '10001', '10001', '11111', '10001', '10001', '10001'],
    'I': ['01110', '00100', '00100', '00100', '00100', '00100', '01110'],
    'K': ['10001', '10010', '10100', '11000', '10100', '10010', '10001'],
    'L': ['10000', '10000', '10000', '10000', '10000', '10000', '11111'],
    'M': ['10001', '11011', '10101', '10101', '10001', '10001', '10001'],
    'N': ['10001', '11001', '10101', '10011', '10001', '10001', '10001'],
    'O': ['01110', '10001', '10001', '10001', '10001', '10001', '01110'],
    'P': ['11110', '10001', '10001', '11110', '10000', '10000', '10000'],
    'R': ['11110', '10001', '10001', '11110', '10100', '10010', '10001'],
    'S': ['01111', '10000', '10000', '01110', '00001', '00001', '11110'],
    'T': ['11111', '00100', '00100', '00100', '00100', '00100', '00100'],
    'U': ['10001', '10001', '10001', '10001', '10001', '10001', '01110'],
    'V': ['10001', '10001', '10001', '10001', '10001', '01010', '00100'],
    'W': ['10001', '10001', '10001', '10101', '10101', '10101', '01010'],
    'Y': ['10001', '10001', '01010', '00100', '00100', '00100', '00100'],
    'Z': ['11111', '00001', '00010', '00100', '01000', '10000', '11111'],
    '!': ['00100', '00100', '00100', '00100', '00100', '00000', '00100'],
}
GLYPHS = ''.join(FONT)


class Canvas:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.pixels = [(0, 0, 0, 0)] * (width * height)

    def put(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.pixels[y * self.width + x] = color

    def get(self, x, y):
        return self.pixels[y * self.width + x]

    def paste(self, other, left, top):
        for y in range(other.height):
            for x in range(other.width):
                color = other.get(x, y)
                if color[3]:
                    self.put(left + x, top + y, color)

    def scaled(self, factor):
        result = Canvas(self.width * factor, self.height * factor)
        result.pixels = [self.get(x // factor, y // factor)
                         for y in range(result.height) for x in range(result.width)]
        return result

    def png(self, path):
        rows = b''.join(b'\0' + bytes(channel for x in range(self.width) for channel in self.get(x, y))
                        for y in range(self.height))
        chunk = lambda kind, data: (struct.pack('>I', len(data)) + kind + data
                                    + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))
        header = struct.pack('>IIBBBBB', self.width, self.height, 8, 6, 0, 0, 0)
        Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
                               + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def ellipse(cx, cy, rx, ry):
    return lambda x, y: ((x + 0.5 - cx) / rx) ** 2 + ((y + 0.5 - cy) / ry) ** 2 <= 1


def bee():
    canvas = Canvas(34, 26)
    cx, cy = 17.0, 15.0
    inside = ellipse(cx, cy, 13.5, 9.5)
    for y in range(26):
        for x in range(34):
            if not inside(x, y):
                continue
            if not all(inside(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                color = OUTLINE
            elif x in (11, 12, 13, 18, 19, 20):
                color = STRIPE
            elif y < cy - 5:
                color = LIGHT
            elif y > cy + 5:
                color = SHADE
            else:
                color = YELLOW
            canvas.put(x, y, color)
    for x, y in ((8, 9), (9, 9), (8, 10)):  # shine
        canvas.put(x, y, WHITE)
    for x in range(25, 29):  # eye
        for y in range(10, 14):
            canvas.put(x, y, WHITE)
    for x, y in ((27, 11), (28, 11), (27, 12), (28, 12)):
        canvas.put(x, y, OUTLINE)
    canvas.put(25, 10, OUTLINE)
    for x, y in ((28, 17), (29, 17)):
        canvas.put(x, y, CHEEK)
    for x, y in ((1, 15), (2, 15), (3, 15), (2, 16), (3, 16)):  # the sting
        canvas.put(x, y, OUTLINE)
    for x, y in ((24, 6), (25, 5), (26, 4), (27, 3), (28, 2)):  # antenna
        canvas.put(x, y, OUTLINE)
    for x, y in ((28, 1), (29, 1), (28, 2), (29, 2)):
        canvas.put(x, y, STRIPE)
    return canvas


def wing(ry):
    canvas = Canvas(20, 12)
    inside = ellipse(10, 6, 9.5, ry)
    for y in range(12):
        for x in range(20):
            if inside(x, y):
                edge = not all(inside(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                canvas.put(x, y, WING_EDGE if edge else WING)
    for x, y in ((6, 4), (7, 4), (8, 4), (6, 5)):
        if inside(x, y):
            canvas.put(x, y, WHITE)
    return canvas


def flower(petal):
    canvas = Canvas(7, 7)
    for x, y in ((3, 1), (2, 2), (4, 2), (1, 3), (5, 3), (2, 4), (4, 4), (3, 5)):
        canvas.put(x, y, petal)
    canvas.put(3, 3, YELLOW)
    canvas.put(3, 6, GRASS_EDGE)
    return canvas


def honeycomb():
    """A tile of hexagonal cells that repeats in both directions."""
    canvas = Canvas(32, 32)
    centres = [(16 * column + (row % 2) * 8 + 4, 8 * row + 4) for row in range(-1, 6) for column in range(-1, 3)]
    for y in range(32):
        for x in range(32):
            distances = sorted(((x + 0.5 - cx) ** 2 * 0.6 + (y + 0.5 - cy) ** 2, cx, cy) for cx, cy in centres)
            nearest, second = math.sqrt(distances[0][0]), math.sqrt(distances[1][0])
            _, cx, cy = distances[0]
            if second - nearest < 1.1:
                color = HONEY_EDGE
            elif x + 0.5 - cx < -1.5 and y + 0.5 - cy < -0.5:
                color = HONEY_LIGHT
            else:
                color = HONEY
            canvas.put(x, y, color)
    return canvas


def cap():
    canvas = Canvas(60, 12)
    for y in range(12):
        for x in range(60):
            corner = (x in (0, 59) and y in (0, 11))
            if corner:
                continue
            if x in (0, 59) or y in (0, 11):
                color = OUTLINE
            elif y == 1:
                color = WHITE if 4 <= x <= 40 else WAX
            elif y >= 8:
                color = WAX_SHADE
            else:
                color = WAX
            canvas.put(x, y, color)
    return canvas


def cloud():
    canvas = Canvas(48, 22)
    blobs = ((12, 13, 8.5), (24, 9, 9), (36, 13, 8.5), (24, 15, 8))
    for y in range(22):
        for x in range(48):
            if any((x + 0.5 - bx) ** 2 + (y + 0.5 - by) ** 2 <= r * r for bx, by, r in blobs):
                canvas.put(x, y, (255, 255, 255, 235) if y < 15 else (226, 241, 251, 235))
    return canvas


def hills():
    canvas = Canvas(128, 40)
    for x in range(128):
        height = 22 + 8 * math.sin(2 * math.pi * x / 128) + 5 * math.sin(4 * math.pi * x / 128 + 1)
        top = int(round(40 - height))
        for y in range(top, 40):
            color = HILL_EDGE if y == top else HILL
            if y > top + 3 and (x * 7 + y * 3) % 23 == 0:
                color = HILL_EDGE
            canvas.put(x, y, color)
    return canvas


def grass():
    canvas = Canvas(32, 16)
    for x in range(32):
        top = 1 if x % 8 in (2, 3, 4) else 2
        for y in range(top, 16):
            if y == top:
                color = GRASS_EDGE
            elif y >= 13:
                color = GRASS_DARK if y == 13 else SOIL_DARK
            elif (x + y) % 8 in (0, 1) and y < 11:
                color = GRASS_DARK
            else:
                color = GRASS
            canvas.put(x, y, color)
    return canvas


def soil():
    canvas = Canvas(32, 32)
    for y in range(32):
        for x in range(32):
            speck = (x * 13 + y * 7) % 29 == 0 or (x * 5 + y * 11) % 31 == 0
            canvas.put(x, y, SOIL_DARK if speck else SOIL)
    return canvas


def atlas():
    canvas = Canvas(SIZE, SIZE)
    drawn = {'BEE': bee(), 'WING_UP': wing(5.5), 'WING_DOWN': wing(3.2), 'FLOWER_PINK': flower((255, 150, 190, 255)),
             'FLOWER_WHITE': flower(WHITE), 'PILLAR': honeycomb(), 'CAP': cap(), 'CLOUD': cloud(), 'HILLS': hills(),
             'GRASS': grass(), 'SOIL': soil()}
    for y in range(4):
        for x in range(4):
            canvas.put(x, y, WHITE)
    for name, sprite in drawn.items():
        x, y, width, height = REGIONS[name]
        assert (sprite.width, sprite.height) == (width, height), name
        canvas.paste(sprite, x, y)
    for index, character in enumerate(GLYPHS):
        for row, bits in enumerate(FONT[character]):
            for column, bit in enumerate(bits):
                if bit == '1':
                    canvas.put(index * 6 + column, FONT_Y + row, WHITE)
    return canvas


def header(canvas, path):
    lines = ['// Generated by art.py: BuzzBee\'s texture atlas. Do not edit.', f'#define ATLAS_SIZE {SIZE}',
             f'#define FONT_Y {FONT_Y}', f'static const char GLYPHS[] = "{GLYPHS}";']
    for name, (x, y, width, height) in REGIONS.items():
        lines.append(f'#define R_{name} ((Region){{{x}, {y}, {width}, {height}}})')
    data = bytes(channel for pixel in canvas.pixels for channel in pixel)
    lines.append(f'static const unsigned char atlas_pixels[{len(data)}] = {{')
    for start in range(0, len(data), 32):
        lines.append(''.join(f'{value},' for value in data[start:start + 32]))
    lines.append('};')
    Path(path).write_text('\n'.join(lines) + '\n')


def scene(width, height):
    """The meadow without the bee: the launch image and the background of the icon."""
    canvas = Canvas(width, height)
    ground = height * 404 // 480
    for y in range(height):
        mix = min(1.0, y / ground)
        color = tuple(int(a + (b - a) * mix) for a, b in zip(SKY_TOP, SKY_BOTTOM)) + (255,)
        for x in range(width):
            canvas.put(x, y, color)
    hill = hills()
    for left in range(0, width, hill.width):
        canvas.paste(hill, left, ground - hill.height + 4)
    blade, earth = grass(), soil()
    for left in range(0, width, 32):
        canvas.paste(blade, left, ground)
        for top in range(ground + 16, height, 32):
            canvas.paste(earth, left, top)
    return canvas


def icon(size):
    small = Canvas(57, 57)
    comb = honeycomb()
    for top in range(0, 57, 32):
        for left in range(0, 57, 32):
            small.paste(comb, left, top)
    bee_sprite, wing_sprite = bee(), wing(5.5)
    small.paste(bee_sprite, 11, 18)
    small.paste(wing_sprite, 15, 14)
    if size == 57:
        return small
    # Twice the size, with the bee drawn at twice its pixels as well.
    large = Canvas(114, 114)
    for top in range(0, 114, 32):
        for left in range(0, 114, 32):
            large.paste(comb, left, top)
    large.paste(bee_sprite.scaled(3), 6, 34)
    large.paste(wing_sprite.scaled(3), 18, 22)
    return large


def main():
    output, bundle = Path(sys.argv[1]), Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    bundle.mkdir(parents=True, exist_ok=True)
    header(atlas(), output / 'atlas.h')
    icon(57).png(bundle / 'Icon.png')
    icon(114).png(bundle / 'Icon@2x.png')
    scene(320, 480).png(bundle / 'Default.png')
    scene(320, 480).scaled(2).png(bundle / 'Default@2x.png')


if __name__ == '__main__':
    main()
