"""Builds the game icon (icon.png, 512x512) from the logo art: the icy S from
STATE, the watery S from SHIFT and the steam puff off the final T, on a dark
lab tile. Run with `python -I tools/icon/make_icon.py` from the project root."""
from PIL import Image, ImageDraw

P = 4  # the logo's art pixel size
logo = Image.open("assets/ui/u1_logo.png").convert("RGBA")
ice_s = logo.crop((52, 72, 164, 220))
water_s = logo.crop((624, 80, 736, 248))
puff = logo.crop((1064, 0, 1196, 80))
puff = puff.crop(puff.getbbox())


def up(im, k):
    """Back to 1 px per art pixel, then k px per art pixel (crisp)."""
    small = im.resize((im.width // P, im.height // P), Image.NEAREST)
    return small.resize((small.width * k, small.height * k), Image.NEAREST)


ice_s, water_s, puff = up(ice_s, 6), up(water_s, 6), up(puff, 4)

S = 512
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# Rounded pixel tile: outer rim, body, inner highlight band (all on the 4 px grid).
d.rounded_rectangle((8, 8, S - 9, S - 9), radius=72, fill=(18, 32, 58, 255))
d.rounded_rectangle((20, 20, S - 21, S - 21), radius=60, fill=(30, 52, 88, 255))
d.rounded_rectangle((32, 32, S - 33, S - 33), radius=48, fill=(22, 38, 66, 255))
# Water line across the lower third.
d.rounded_rectangle((32, 396, S - 33, S - 33), radius=48, fill=(26, 58, 104, 255))
d.rectangle((32, 396, S - 33, 420), fill=(26, 58, 104, 255))
for x in range(40, S - 40, 24):
    d.rectangle((x, 392, x + 11, 395), fill=(70, 130, 210, 255))

def paste(src, x, y):
    img.alpha_composite(src, (x, y))

def shadow(src):
    sh = Image.new("RGBA", src.size, (6, 12, 24, 0))
    sh.putalpha(src.split()[3].point(lambda a: 160 if a else 0))
    return sh

ix, iy = 72, 150
wx, wy = 266, 168
paste(shadow(ice_s), ix + 8, iy + 8)
paste(shadow(water_s), wx + 8, wy + 8)
paste(ice_s, ix, iy)
paste(water_s, wx, wy)
paste(puff, 296, 44)

img.save("icon.png")
print("wrote icon.png")
