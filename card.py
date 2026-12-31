"""Siket Jobs branded job cards (1080 x 1080 PNG) made with Pillow.

5 designs are drawn by code and rotate automatically (style number = job id % number of
styles). You can add more by putting TEXT-FREE background pictures (png / jpg / webp) in
assets/templates/ : the bot puts the job text on top of them and adds them to the rotation.

Files used (all optional except the fonts):
  Poppins-*.ttf            fonts (here or in assets/)
  assets/logo.png          your Siket Jobs logo (transparent PNG)
  assets/logos/*.png       employer logos, named like  commercial-bank-of-ethiopia.png
  assets/templates/*       background pictures with no text
"""
import datetime as dt
import glob
import io
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import logos

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
TEMPLATE_DIR = os.path.join(ASSETS, "templates")

SIZE = 1080
BLUE_TOP = (13, 146, 193)       # #0D92C1
BLUE_BOTTOM = (10, 127, 169)    # #0A7FA9
PRIMARY = (11, 137, 181)        # #0B89B5
LIME = (217, 223, 29)           # #D9DF1D
DARK_LIME = (170, 178, 12)      # lime that stays readable on white
NAVY = (15, 23, 42)             # #0F172A
SLATE = (71, 85, 105)
LIGHT = (248, 250, 252)         # #F8FAFC
WHITE = (255, 255, 255)

TG_HANDLE = os.environ.get("TELEGRAM_HANDLE", "@siketjob")

FONT_NAMES = {
    "bold": ["Poppins-Bold.ttf"],
    "semibold": ["Poppins-SemiBold.ttf", "Poppins-Bold.ttf"],
    "regular": ["Poppins-Regular.ttf"],
}
FALLBACKS = {
    "bold": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "semibold": "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "regular": "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
}


# ---------- small helpers ----------
def font(weight, size):
    paths = [os.path.join(folder, n) for n in FONT_NAMES[weight] for folder in (ASSETS, HERE)]
    paths.append(FALLBACKS[weight])
    for path in paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size)


def pretty_date(value):
    try:
        return dt.date.fromisoformat(str(value)[:10]).strftime("%d %b %Y").lstrip("0")
    except (ValueError, TypeError):
        return "Not stated"


def wrap(draw, text, fnt, max_width):
    lines, line = [], ""
    for word in str(text).split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=fnt) <= max_width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def fit(draw, text, weight, max_width, max_lines, start, stop, max_height=SIZE):
    """Biggest font size (start down to stop) where the text fits in max_lines lines.
    max_height leaves room for what comes under the text."""
    for size in range(start, stop - 1, -2):
        fnt = font(weight, size)
        lines = wrap(draw, text, fnt, max_width)
        if len(lines) <= max_lines and len(lines) * int(size * 1.22) <= max_height:
            return fnt, lines
    fnt = font(weight, stop)
    lines = wrap(draw, text, fnt, max_width)[:max_lines]
    if lines:
        lines[-1] = lines[-1].rstrip(". ,") + "..."
    return fnt, lines


def draw_lines(draw, lines, fnt, x, y, fill, spacing=1.22, center=None):
    for line in lines:
        if center is not None:
            x = center - draw.textlength(line, font=fnt) / 2
        draw.text((x, y), line, font=fnt, fill=fill)
        y += int(fnt.size * spacing)
    return y


def gradient(img, top, bottom):
    draw = ImageDraw.Draw(img)
    for y in range(SIZE):
        t = y / (SIZE - 1)
        draw.line([(0, y), (SIZE, y)],
                  fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))


def overlay(img, shapes):
    """shapes: functions that draw on an RGBA layer (for transparent shapes)."""
    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for shape in shapes:
        shape(d)
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


def letterspaced(draw, xy, text, fnt, fill, gap=10, center=None):
    widths = [draw.textlength(c, font=fnt) for c in text]
    total = sum(widths) + gap * (len(text) - 1)
    x = center - total / 2 if center is not None else xy[0]
    for char, w in zip(text, widths):
        draw.text((x, xy[1]), char, font=fnt, fill=fill)
        x += w + gap


def shadow(img, box, radius, blur=18, offset=10, alpha=70):
    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    x0, y0, x1, y1 = box
    ImageDraw.Draw(layer).rounded_rectangle([x0, y0 + offset, x1, y1 + offset], radius=radius,
                                            fill=(15, 23, 42, alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


# ---------- brand pieces ----------
def logo_pill(img, draw, x, y, height=84, flat_left=False):
    """White rounded pill with the Siket Jobs logo inside. Returns the right edge.
    flat_left=True makes the pill touch the left edge of the picture."""
    path = os.path.join(ASSETS, "logo.png")
    pad_x, pad_y = 32, 14
    logo = None
    if os.path.exists(path):
        logo = Image.open(path).convert("RGBA")
        h = height - 2 * pad_y
        logo = logo.resize((max(1, int(logo.width * h / logo.height)), h), Image.LANCZOS)
        width = logo.width + 2 * pad_x
    else:
        big = font("bold", int(height * 0.62))
        w1 = draw.textlength("Siket ", font=big)
        w2 = draw.textlength("JOBS", font=big)
        width = int(w1 + w2 + 2 * pad_x)
    draw.rounded_rectangle([x, y, x + width, y + height], radius=height // 2, fill=WHITE)
    if flat_left:
        draw.rectangle([x, y, x + height // 2, y + height], fill=WHITE)
    if logo is not None:
        img.paste(logo, (x + pad_x, y + pad_y), logo)
        return x + width
    ty = y + (height - big.size) // 2 - 6
    draw.text((x + pad_x, ty), "Siket", font=big, fill=PRIMARY)
    draw.text((x + pad_x + w1, ty), "JOBS", font=big, fill=DARK_LIME)
    return x + width


def logo_plain(img, draw, x, y, height=80):
    """The logo straight on a light background (no pill)."""
    path = os.path.join(ASSETS, "logo.png")
    if os.path.exists(path):
        logo = Image.open(path).convert("RGBA")
        logo = logo.resize((max(1, int(logo.width * height / logo.height)), height), Image.LANCZOS)
        img.paste(logo, (x, y), logo)
        return
    big = font("bold", int(height * 0.8))
    w1 = draw.textlength("Siket ", font=big)
    draw.text((x, y), "Siket", font=big, fill=PRIMARY)
    draw.text((x + w1, y), "JOBS", font=big, fill=DARK_LIME)


def employer_row(img, draw, job, x, y, max_w, badge_size, color, start=42, stop=28,
                 weight="semibold", center=None):
    """Employer logo badge side by side with the company name. Returns the new y."""
    badge, source = logos.get_badge(job, badge_size)
    print(f"  logo for {job.get('company')!r}: {source}")
    gap = 24
    text_w = max_w - badge_size - gap
    fnt, lines = fit(draw, job["company"], weight, text_w, 2, start, stop)
    text_h = int(fnt.size * 1.25) * len(lines)
    if center is not None:  # centred row (single line)
        line_w = max(draw.textlength(line, font=fnt) for line in lines)
        x = int(center - (badge_size + gap + line_w) / 2)
    img.paste(badge, (x, y), badge)
    ty = y + max(0, (badge_size - text_h) // 2)
    draw_lines(draw, lines, fnt, x + badge_size + gap, ty, color, spacing=1.25)
    return y + max(badge_size, text_h)


def dot_line(draw, x, y, text, fnt, dot_color, text_color, max_w):
    fnt_fit, lines = fit(draw, text, "regular", max_w - 40, 1, fnt, 26)
    draw.ellipse([x, y + int(fnt_fit.size * 0.42), x + 18, y + int(fnt_fit.size * 0.42) + 18],
                 fill=dot_color)
    draw.text((x + 36, y), lines[0], font=fnt_fit, fill=text_color)
    return y + int(fnt_fit.size * 1.5)


def deadline_pill(draw, x, y, job, bg=LIME, fg=NAVY, size=38, height=78):
    fnt = font("semibold", size)
    text = f"Deadline: {pretty_date(job.get('deadline'))}"
    width = draw.textlength(text, font=fnt)
    draw.rounded_rectangle([x, y, x + width + 64, y + height], radius=height // 2, fill=bg)
    draw.text((x + 32, y + (height - size) // 2 - 6), text, font=fnt, fill=fg)
    return x + width + 64


def site_text(site):
    return (site or os.environ.get("SITE_URL", "https://siketjobs.et")).replace(
        "https://", "").replace("http://", "").rstrip("/")


# ---------- design 0: Classic (white card on teal) ----------
def design_classic(job, site):
    img = Image.new("RGB", (SIZE, SIZE), BLUE_TOP)
    gradient(img, BLUE_TOP, BLUE_BOTTOM)
    img = overlay(img, [
        lambda d: d.ellipse([700, -250, 1300, 350], fill=(255, 255, 255, 22)),
        lambda d: d.ellipse([-300, 800, 300, 1400], fill=(217, 223, 29, 28)),
    ])
    draw = ImageDraw.Draw(img)
    logo_pill(img, draw, 60, 52)

    pill_font = font("semibold", 28)
    pw = draw.textlength("NEW VACANCY", font=pill_font)
    draw.rounded_rectangle([1020 - pw - 56, 66, 1020, 122], radius=28, fill=LIME)
    draw.text((1020 - pw - 28, 74), "NEW VACANCY", font=pill_font, fill=NAVY)

    top, bottom = 185, 915
    draw.rounded_rectangle([70, top, 1010, bottom], radius=44, fill=WHITE)
    draw.rounded_rectangle([70, top, 90, bottom], radius=10, fill=LIME)
    x0, max_w, y = 130, 820, top + 64

    category = job.get("category")
    if category and category != "Other":
        draw.text((x0, y), str(category).upper(), font=font("semibold", 30), fill=PRIMARY)
        y += 64
    fnt, lines = fit(draw, job["title"], "bold", max_w, 3, 88, 44, max_height=229)
    y = draw_lines(draw, lines, fnt, x0, y, NAVY) + 34
    y = employer_row(img, draw, job, x0, y, max_w, 120, PRIMARY, start=42, stop=30)
    if job.get("location"):
        y = dot_line(draw, x0, y + 30, job["location"], 36, LIME, SLATE, max_w)
    deadline_pill(draw, x0, bottom - 48 - 78, job)

    draw.text((70, 948), "Read full details & apply", font=font("semibold", 42), fill=WHITE)
    draw.text((70, 1004), f"{site_text(site)}  |  Telegram {TG_HANDLE}", font=font("bold", 30),
              fill=LIME)
    return img


# ---------- design 1: Spotlight (teal with a lime beam) ----------
def design_spotlight(job, site):
    img = Image.new("RGB", (SIZE, SIZE), PRIMARY)
    gradient(img, BLUE_TOP, BLUE_BOTTOM)
    img = overlay(img, [
        lambda d: d.polygon([(760, 0), (1080, 0), (1080, 1080), (560, 1080)], fill=LIME + (255,)),
        lambda d: d.polygon([(690, 0), (760, 0), (560, 1080), (470, 1080)],
                            fill=(255, 255, 255, 38)),
    ])
    draw = ImageDraw.Draw(img)
    logo_pill(img, draw, 0, 56, flat_left=True)

    letterspaced(draw, (70, 200), "NEW VACANCY", font("semibold", 30), LIME, gap=8)
    fnt, lines = fit(draw, job["title"], "bold", 580, 4, 84, 46)
    y = draw_lines(draw, lines, fnt, 70, 262, WHITE) + 26
    y = employer_row(img, draw, job, 70, y, 540, 100, WHITE, start=38, stop=28)
    if job.get("location"):
        dot_line(draw, 70, y + 20, job["location"], 34, LIME, WHITE, 540)

    # deadline panel inside the beam
    draw.rounded_rectangle([650, 700, 1020, 900], radius=36, fill=NAVY)
    draw.text((684, 726), "DEADLINE", font=font("semibold", 28), fill=LIME)
    date_fnt = font("bold", 50)
    draw.text((684, 782), pretty_date(job.get("deadline")), font=date_fnt, fill=WHITE)

    draw.text((70, 930), site_text(site), font=font("bold", 44), fill=WHITE)
    draw.text((70, 992), f"Telegram: {TG_HANDLE}", font=font("regular", 32), fill=WHITE)
    return img


# ---------- design 2: Clean light ----------
def chip(draw, x, y, text, fnt, fill=None, outline=PRIMARY, color=NAVY):
    w = draw.textlength(text, font=fnt) + 56
    h = int(fnt.size * 2.0)
    draw.rounded_rectangle([x, y, x + w, y + h], radius=h // 2, fill=fill or WHITE,
                           outline=None if fill else outline, width=3)
    draw.text((x + 28, y + (h - fnt.size) // 2 - 5), text, font=fnt, fill=color)
    return w, h


def design_clean(job, site):
    img = Image.new("RGB", (SIZE, SIZE), LIGHT)
    gradient(img, (236, 246, 252), WHITE)
    draw = ImageDraw.Draw(img)
    draw.arc([800, -470, 1520, 250], start=100, end=190, fill=PRIMARY, width=10)
    draw.arc([1000, -60, 1640, 580], start=145, end=235, fill=LIME, width=10)

    logo_plain(img, draw, 70, 62, 84)
    draw.rounded_rectangle([70, 200, 70 + 300, 200 + 54], radius=27, fill=LIME)
    letterspaced(draw, (70, 206), "NEW VACANCY", font("semibold", 26), NAVY, gap=5, center=70 + 150)

    category = job.get("category")
    y = 300
    if category and category != "Other":
        draw.text((70, y), str(category).upper(), font=font("semibold", 30), fill=PRIMARY)
        y += 58
    fnt, lines = fit(draw, job["title"], "bold", 880, 3, 96, 46, max_height=228)
    y = draw_lines(draw, lines, fnt, 70, y, NAVY) + 30
    y = employer_row(img, draw, job, 70, y, 900, 128, SLATE, start=44, stop=30)
    y += 40

    chip_font = font("semibold", 32)
    x, row_h = 70, 0
    items = []
    if job.get("location"):
        items.append((job["location"], None, PRIMARY, NAVY))
    if job.get("job_type"):
        items.append((job["job_type"], None, PRIMARY, NAVY))
    items.append((f"Deadline: {pretty_date(job.get('deadline'))}", LIME, None, NAVY))
    for text, fill, outline, color in items:
        text = text if len(text) <= 28 else text[:26] + "..."
        w = draw.textlength(text, font=chip_font) + 56
        if x + w > 1010:
            x, y = 70, y + row_h + 18
        w, row_h = chip(draw, x, y, text, chip_font, fill=fill, outline=outline or PRIMARY,
                        color=color)
        x += w + 20

    # footer pill
    label = f"{site_text(site)}   |   Telegram {TG_HANDLE}"
    ffont = font("semibold", 34)
    w = draw.textlength(label, font=ffont) + 80
    px = (SIZE - w) / 2
    draw.rounded_rectangle([px, 950, px + w, 1030], radius=40, fill=WHITE, outline=PRIMARY,
                           width=4)
    draw.text((px + 40, 950 + (80 - 34) // 2 - 6), label, font=ffont, fill=NAVY)
    return img


# ---------- design 3: Now hiring ----------
def design_hiring(job, site):
    img = Image.new("RGB", (SIZE, SIZE), PRIMARY)
    gradient(img, (11, 137, 181), (8, 52, 104))
    draw = ImageDraw.Draw(img)
    logo_pill(img, draw, 60, 50)

    letterspaced(draw, (0, 160), "NOW", font("semibold", 40), WHITE, gap=26, center=SIZE / 2)
    for size in range(230, 100, -6):
        big = font("bold", size)
        if draw.textlength("HIRING", font=big) <= 920:
            break
    box = draw.textbbox((0, 0), "HIRING", font=big)
    top_y = 245
    draw.text(((SIZE - (box[2] - box[0])) / 2 - box[0], top_y - box[1]), "HIRING", font=big,
              fill=LIME)
    y = top_y + (box[3] - box[1]) + 40
    sub = font("semibold", 50)
    text = f"Apply via {site_text(site)}"
    draw.text(((SIZE - draw.textlength(text, font=sub)) / 2, y), text, font=sub, fill=WHITE)
    y += 96

    tfont, tlines = fit(draw, job["title"], "semibold", 800, 2, 46, 32)
    lh = int(tfont.size * 1.3)
    ph = lh * len(tlines) + 44
    draw.rounded_rectangle([70, y, 1010, y + ph], radius=min(60, ph // 2), outline=LIME, width=4)
    draw_lines(draw, tlines, tfont, 0, y + 20, LIME, spacing=1.3, center=SIZE / 2)
    y += ph + 38

    y = employer_row(img, draw, job, 70, y, 940, 96, WHITE, start=38, stop=28, center=SIZE / 2)
    y += 36

    bullets = []
    if job.get("location"):
        bullets.append(job["location"])
    if job.get("job_type"):
        bullets.append(job["job_type"])
    bullets.append(f"Deadline: {pretty_date(job.get('deadline'))}")
    bfont = font("regular", 34)
    text = "      ".join(["   " + b for b in bullets])
    while draw.textlength(text, font=bfont) > 940 and bfont.size > 26:
        bfont = font("regular", bfont.size - 2)
        text = "      ".join(["   " + b for b in bullets])
    if draw.textlength(text, font=bfont) > 940:  # still too wide: stack in two lines
        rows = [bullets[:-1], bullets[-1:]]
    else:
        rows = [bullets]
    for row in rows:
        row = [r for r in row if r]
        if not row:
            continue
        parts = [r if len(r) <= 34 else r[:32] + "..." for r in row]
        widths = [draw.textlength(p, font=bfont) + 34 for p in parts]
        total = sum(widths) + 50 * (len(parts) - 1)
        x = (SIZE - total) / 2
        for part, w in zip(parts, widths):
            draw.ellipse([x, y + 13, x + 16, y + 29], fill=LIME)
            draw.text((x + 30, y), part, font=bfont, fill=WHITE)
            x += w + 50
        y += int(bfont.size * 1.5)

    foot = font("regular", 34)
    draw.text((70, 1005), f"www.{site_text(site)}", font=foot, fill=WHITE)
    label = f"Telegram: {TG_HANDLE}"
    lw = draw.textlength(label, font=foot)
    cx = 1010 - lw - 60
    draw.ellipse([cx, 1000, cx + 50, 1050], fill=WHITE)
    draw.polygon([(cx + 11, 1026), (cx + 40, 1012), (cx + 33, 1040), (cx + 25, 1031),
                  (cx + 20, 1037), (cx + 19, 1029)], fill=PRIMARY)
    draw.text((cx + 64, 1005), label, font=foot, fill=WHITE)
    return img


# ---------- design 4: Navy bold ----------
def design_navy(job, site):
    img = Image.new("RGB", (SIZE, SIZE), NAVY)
    img = overlay(img, [
        lambda d: d.ellipse([540, 600, 1400, 1460], fill=PRIMARY + (255,)),
        lambda d: d.ellipse([640, 700, 1300, 1360], outline=LIME + (255,), width=6),
        lambda d: d.ellipse([-140, -140, 260, 260], fill=LIME + (40,)),
    ])
    draw = ImageDraw.Draw(img)
    logo_pill(img, draw, 60, 52)
    draw.rectangle([70, 196, 150, 204], fill=LIME)
    letterspaced(draw, (70, 218), "NEW VACANCY", font("semibold", 30), LIME, gap=8)

    fnt, lines = fit(draw, job["title"], "bold", 900, 3, 96, 46, max_height=243)
    y = draw_lines(draw, lines, fnt, 70, 280, WHITE) + 30

    panel_h = 148
    draw.rounded_rectangle([70, y, 1010, y + panel_h], radius=36, fill=(30, 41, 59))
    employer_row(img, draw, job, 100, y + (panel_h - 100) // 2, 880, 100, WHITE, start=38, stop=28)
    y += panel_h + 30

    if job.get("location"):
        y = dot_line(draw, 70, y, job["location"], 36, LIME, WHITE, 900)
    if job.get("job_type"):
        y = dot_line(draw, 70, y, job["job_type"], 36, LIME, WHITE, 900)
    deadline_pill(draw, 70, y + 18, job)

    draw.text((70, 950), site_text(site), font=font("bold", 44), fill=WHITE)
    draw.text((70, 1006), f"Telegram {TG_HANDLE}", font=font("regular", 30), fill=(203, 213, 225))
    return img


# ---------- optional: your own text-free background pictures ----------
def template_files():
    mode = os.environ.get("CARD_STYLES", "all").lower()  # all | code | templates
    if mode == "code" or not os.path.isdir(TEMPLATE_DIR):
        return []
    files = []
    for pattern in ("*.png", "*.jpg", "*.jpeg", "*.webp"):
        files += glob.glob(os.path.join(TEMPLATE_DIR, pattern))
    return sorted(files)


def design_template(job, site, path):
    img = ImageOps.fit(Image.open(path).convert("RGB"), (SIZE, SIZE), Image.LANCZOS)
    draw = ImageDraw.Draw(img)
    logo_pill(img, draw, 0, 56, flat_left=True)

    top, bottom = 250, 880
    panel = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle([70, top, 1010, bottom], radius=44,
                                            fill=(255, 255, 255, 236))
    img = Image.alpha_composite(img.convert("RGBA"), panel).convert("RGB")
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([70, top, 90, bottom], radius=10, fill=LIME)
    x0, max_w, y = 130, 820, top + 40
    category = job.get("category")
    if category and category != "Other":
        draw.text((x0, y), str(category).upper(), font=font("semibold", 26), fill=PRIMARY)
        y += 50
    fnt, lines = fit(draw, job["title"], "bold", max_w, 3, 72, 42)
    y = draw_lines(draw, lines, fnt, x0, y, NAVY) + 16
    y = employer_row(img, draw, job, x0, y, max_w, 96, PRIMARY, start=38, stop=28)
    if job.get("location"):
        dot_line(draw, x0, y + 14, job["location"], 32, LIME, SLATE, max_w)
    deadline_pill(draw, x0, bottom - 40 - 72, job, size=34, height=72)

    label = site_text(site)
    ffont = font("bold", 40)
    w = draw.textlength(label, font=ffont) + 90
    px = (SIZE - w) / 2
    draw.rounded_rectangle([px, 944, px + w, 1024], radius=40, fill=WHITE, outline=PRIMARY, width=4)
    draw.text((px + 45, 944 + (80 - 40) // 2 - 7), label, font=ffont, fill=NAVY)
    return img


CODED_STYLES = [design_classic, design_spotlight, design_clean, design_hiring, design_navy]


def style_count():
    return len(CODED_STYLES) + len(template_files())


def build_card(job, site=None, style=0):
    """Return PNG bytes. `style` can be any number: it wraps around the available designs."""
    templates = template_files()
    if templates and os.environ.get("CARD_STYLES", "all").lower() == "templates":
        img = design_template(job, site, templates[int(style) % len(templates)])
    else:
        index = int(style) % (len(CODED_STYLES) + len(templates))
        if index < len(CODED_STYLES):
            img = CODED_STYLES[index](job, site)
        else:
            img = design_template(job, site, templates[index - len(CODED_STYLES)])
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=True)
    return buf.getvalue()
