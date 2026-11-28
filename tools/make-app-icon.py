# /// script
# dependencies = ["pillow"]
# ///
"""Draw the PortQuarry icon: a small glossy home screen on a pinstriped blue field."""
import sys

from PIL import Image, ImageDraw, ImageFilter

SIZE = 1024
SCALE = 2
side = SIZE * SCALE


def gradient(size, top, bottom):
    image = Image.new('RGB', (1, size[1]))
    for y in range(size[1]):
        t = y / (size[1] - 1)
        image.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return image.resize(size)


def rounded(size, radius, fill):
    mask = Image.new('L', size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius, fill=255)
    layer = fill.convert('RGBA')
    layer.putalpha(mask)
    return layer


icon = gradient((side, side), (58, 96, 150), (20, 38, 74)).convert('RGBA')
stripes = ImageDraw.Draw(icon)
for x in range(0, side, 12 * SCALE):
    stripes.line((x, 0, x, side), fill=(255, 255, 255, 7), width=2 * SCALE)

# The screen: a dark glass panel with four tiles, like a tiny home screen.
panel = (side * 0.2, side * 0.14, side * 0.8, side * 0.86)
width, height = int(panel[2] - panel[0]), int(panel[3] - panel[1])
shadow = Image.new('RGBA', (side, side), (0, 0, 0, 0))
ImageDraw.Draw(shadow).rounded_rectangle((panel[0], panel[1] + 14 * SCALE, panel[2], panel[3] + 14 * SCALE), 70 * SCALE, fill=(0, 0, 0, 150))
icon.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18 * SCALE)))
icon.alpha_composite(rounded((width, height), 70 * SCALE, gradient((width, height), (36, 40, 48), (10, 12, 16))), (int(panel[0]), int(panel[1])))
ImageDraw.Draw(icon).rounded_rectangle(panel, 70 * SCALE, outline=(190, 200, 215, 255), width=5 * SCALE)

tiles = [((120, 200, 90), (60, 140, 40)), ((250, 190, 70), (225, 120, 30)),
         ((95, 170, 240), (40, 100, 200)), ((240, 110, 100), (190, 50, 50))]
tile = int(width * 0.3)
gap = (width - 2 * tile) // 3
for index, (top, bottom) in enumerate(tiles):
    x = int(panel[0]) + gap + (index % 2) * (tile + gap)
    y = int(panel[1]) + int(height * 0.16) + (index // 2) * (tile + gap)
    icon.alpha_composite(rounded((tile, tile), tile // 5, gradient((tile, tile), top, bottom)), (x, y))
    gloss = Image.new('RGBA', (tile, tile), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).ellipse((-tile * 0.3, -tile * 0.9, tile * 1.3, tile * 0.45), fill=(255, 255, 255, 70))
    clipped = Image.new('RGBA', (tile, tile), (0, 0, 0, 0))
    clipped.paste(gloss, (0, 0), rounded((tile, tile), tile // 5, Image.new('RGB', (tile, tile), 'white')))
    icon.alpha_composite(clipped, (x, y))

# The home button.
centre = (side // 2, int(panel[3] - height * 0.1))
radius = int(width * 0.075)
ImageDraw.Draw(icon).ellipse((centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius),
                             outline=(150, 158, 172, 255), width=4 * SCALE)
inner = radius * 0.42
ImageDraw.Draw(icon).rounded_rectangle((centre[0] - inner, centre[1] - inner, centre[0] + inner, centre[1] + inner),
                                       inner * 0.3, outline=(150, 158, 172, 255), width=3 * SCALE)

icon.convert('RGB').resize((SIZE, SIZE), Image.LANCZOS).save(sys.argv[1])
