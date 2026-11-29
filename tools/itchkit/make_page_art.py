"""Builds the itch.io page art into ../state-shift-builds/itch/page/.
Run from the project root: python -I tools/itchkit/make_page_art.py"""
import os
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageEnhance

OUT = os.path.join("..", "state-shift-builds", "itch", "page")
os.makedirs(OUT, exist_ok=True)
FONT = "assets/fonts/PixelifySans.ttf"

ICE = (200, 236, 255)
ICE_DARK = (120, 180, 230)
WATER = (70, 140, 255)
INK = (10, 18, 34)
BG = (16, 26, 44)

backdrop = Image.open("assets/ui/menu_backdrop/u6_menu_backdrop_f01.png").convert("RGBA")
logo = Image.open("assets/ui/u1_logo.png").convert("RGBA")
logo = logo.crop(logo.getbbox())


def save(img, name):
    img.save(os.path.join(OUT, name))
    print(name, img.size)


# --- Banner (960 x 400): title-screen lab with the logo above the three blobs ---
ban = backdrop.crop((0, 40, 960, 480)).copy()
glow = Image.new("RGBA", ban.size, (0, 0, 0, 0))
ImageDraw.Draw(glow).ellipse((130, -40, 830, 230), fill=(8, 16, 30, 170))
ban.alpha_composite(glow.filter(ImageFilter.GaussianBlur(30)))
lw = 760
lg = logo.resize((lw, round(logo.height * lw / logo.width)), Image.NEAREST)
shadow = Image.new("RGBA", lg.size, (*INK, 0))
shadow.putalpha(lg.split()[3].point(lambda a: 200 if a else 0))
ban.alpha_composite(shadow, ((960 - lw) // 2 + 6, 26 + 6))
ban.alpha_composite(lg, ((960 - lw) // 2, 26))
save(ban.convert("RGB"), "banner_960x440.png")

# --- Page background (1920 x 1080): the lab, dark and quiet behind the page column ---
bg = backdrop.resize((1920, 1080), Image.NEAREST).convert("RGB")
bg = ImageEnhance.Brightness(bg).enhance(0.35)
vig = Image.new("L", bg.size, 0)
ImageDraw.Draw(vig).ellipse((-300, -200, 2220, 1280), fill=255)
vig = vig.filter(ImageFilter.GaussianBlur(160))
bg = Image.composite(bg, Image.new("RGB", bg.size, BG), vig)
save(bg, "background_1920x1080.jpg")


# --- Section headers: icy pixel text with a dark outline and a water underline ---
def header(text, name, px=18, k=2):
    """Crisp pixel header: render small, threshold, outline, then scale up k times."""
    f = ImageFont.truetype(FONT, px * 1.34)
    tw = int(f.getlength(text)) + 1
    w, h = tw + 6, px + 10
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((3, 1), text, font=f, fill=255)
    mask = mask.point(lambda v: 255 if v > 110 else 0)
    outline = mask.filter(ImageFilter.MaxFilter(3))
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    im.paste(Image.new("RGBA", im.size, (*INK, 255)), (0, 0), outline)
    grad = Image.new("RGBA", im.size)
    gd = ImageDraw.Draw(grad)
    for y in range(h):
        c = ICE if y < px * 0.55 else ICE_DARK
        gd.line((0, y, w, y), fill=(*c, 255))
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)
    y = px + 5
    d.line((3, y, 3 + tw - 2, y), fill=(*WATER, 255))
    for x in range(3, 3 + tw - 2, 6):
        d.line((x, y + 2, x + 1, y + 2), fill=(*WATER, 150))
    im = im.resize((w * k, h * k), Image.NEAREST)
    save(im, name)


header("Three states", "h_states.png")
header("12 chapters, 6 views", "h_chapters.png")
header("Controls", "h_controls.png")
header("About", "h_about.png")

# --- State cards: the three blobs from the title screen with their rules ---
cards = Image.new("RGBA", (630, 232), (0, 0, 0, 0))
d = ImageDraw.Draw(cards)
centers = [318, 480, 642]  # blob centres on the title-screen shelf
titles = [("ICE", ICE), ("WATER", (110, 170, 255)), ("STEAM", (235, 240, 250))]
lines = [["slides", "survives spikes", "shatters floors"],
         ["jumps", "drips through", "grates"],
         ["floats up", "rides fans", "can't go down"]]
ft = ImageFont.truetype(FONT, 26)
fl = ImageFont.truetype(FONT, 17)
for i in range(3):
    x0 = i * 210
    box = (x0 + 6, 4, x0 + 204, 226)
    d.rounded_rectangle(box, radius=14, fill=(20, 34, 58, 255))
    # Top of the card is a window onto the lab shelf, clipped to the card's corners.
    win = backdrop.crop((centers[i] - 99, 282, centers[i] + 99, 400))
    m = Image.new("L", cards.size, 0)
    ImageDraw.Draw(m).rounded_rectangle(box, radius=14, fill=255)
    m = m.crop((x0 + 6, 4, x0 + 204, 122))
    cards.paste(win, (x0 + 6, 4), m)
    d.rounded_rectangle(box, radius=14, outline=(60, 100, 150, 255), width=3)
    name, col = titles[i]
    d.text((x0 + 105, 140), name, font=ft, fill=col, anchor="mm")
    for k, ln in enumerate(lines[i]):
        d.text((x0 + 105, 170 + k * 19), ln, font=fl, fill=(190, 205, 225), anchor="mm")
save(cards, "states.png")

# --- Six views grid (630 wide): one thumbnail per camera perspective ---
SHOTS = os.path.join("..", "state-shift-builds", "itch", "shots")
views = [(1, "Side-scroller"), (2, "Top-down"), (3, "Third person"),
         (5, "Isometric"), (6, "2.5D side view"), (8, "First person")]
tw, th, gap = 204, 115, 9
grid = Image.new("RGBA", (3 * tw + 2 * gap, 2 * (th + 26) + gap), (0, 0, 0, 0))
gd = ImageDraw.Draw(grid)
fl = ImageFont.truetype(FONT, 17)
for n, (ch, label) in enumerate(views):
    im = Image.open(os.path.join(SHOTS, "ch%02d.png" % ch)).convert("RGB")
    W, H = im.size
    ch_h = W * 9 // 16
    im = im.crop((0, (H - ch_h) // 2, W, (H - ch_h) // 2 + ch_h)).resize((tw, th), Image.LANCZOS)
    x, y = (n % 3) * (tw + gap), (n // 3) * (th + 26 + gap)
    m = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, tw - 1, th - 1), radius=10, fill=255)
    grid.paste(im, (x, y), m)
    gd.rounded_rectangle((x, y, x + tw - 1, y + th - 1), radius=10, outline=(60, 100, 150, 255), width=2)
    gd.text((x + tw // 2, y + th + 13), "Ch %d · %s" % (ch, label), font=fl, fill=(190, 205, 225), anchor="mm")
save(grid, "views.png")
