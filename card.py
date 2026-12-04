"""Siket Jobs branded job card (1080 x 1080 PNG) made with Pillow.

Fonts: put Poppins-Bold.ttf, Poppins-SemiBold.ttf and Poppins-Regular.ttf in the
assets/ folder. Optional: put your logo in assets/logo.png (transparent PNG);
it is drawn inside a white pill so it is readable on the blue background.
"""
import datetime as dt
import io
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")

SIZE = 1080
BLUE_TOP = (13, 146, 193)      # #0D92C1
BLUE_BOTTOM = (10, 127, 169)   # #0A7FA9
PRIMARY = (11, 137, 181)       # #0B89B5
LIME = (217, 223, 29)          # #D9DF1D
NAVY = (15, 23, 42)            # #0F172A
SLATE = (71, 85, 105)
WHITE = (255, 255, 255)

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


def font(weight, size):
    paths = [os.path.join(ASSETS, name) for name in FONT_NAMES[weight]] + [FALLBACKS[weight]]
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


def fit(draw, text, weight, max_width, max_lines, start, stop):
    """Biggest font size (start down to stop) where text fits in max_lines."""
    for size in range(start, stop - 1, -2):
        fnt = font(weight, size)
        lines = wrap(draw, text, fnt, max_width)
        if len(lines) <= max_lines:
            return fnt, lines
    fnt = font(weight, stop)
    lines = wrap(draw, text, fnt, max_width)[:max_lines]
    if lines:
        lines[-1] = lines[-1].rstrip(". ,") + "..."
    return fnt, lines


def gradient(img):
    draw = ImageDraw.Draw(img)
    for y in range(SIZE):
        t = y / (SIZE - 1)
        color = tuple(int(BLUE_TOP[i] + (BLUE_BOTTOM[i] - BLUE_TOP[i]) * t) for i in range(3))
        draw.line([(0, y), (SIZE, y)], fill=color)


def draw_logo(img, draw, x, y):
    logo_path = os.path.join(ASSETS, "logo.png")
    if os.path.exists(logo_path):
        logo = Image.open(logo_path).convert("RGBA")
        height = 70
        logo = logo.resize((max(1, int(logo.width * height / logo.height)), height))
        pad = 18
        draw.rounded_rectangle(
            [x, y, x + logo.width + 2 * pad, y + height + 2 * pad], radius=28, fill=WHITE
        )
        img.paste(logo, (x + pad, y + pad), logo)
        return
    big = font("bold", 66)
    draw.text((x, y), "Siket", font=big, fill=WHITE)
    width = draw.textlength("Siket ", font=big)
    draw.text((x + width, y), "JOBS", font=big, fill=LIME)


def build_card(job, site_text=None):
    site_text = site_text or os.environ.get("SITE_URL", "https://siket-jobs-nmw8.vercel.app")
    site_text = site_text.replace("https://", "").replace("http://", "").rstrip("/")

    img = Image.new("RGB", (SIZE, SIZE), BLUE_TOP)
    gradient(img)

    # soft decorative circles
    overlay = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.ellipse([700, -250, 1300, 350], fill=(255, 255, 255, 22))
    od.ellipse([-300, 800, 300, 1400], fill=(217, 223, 29, 28))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    draw_logo(img, draw, 70, 55)

    # "NEW VACANCY" pill (top right)
    pill_font = font("semibold", 28)
    pill_text = "NEW VACANCY"
    pw = draw.textlength(pill_text, font=pill_font)
    draw.rounded_rectangle([1010 - pw - 56, 70, 1010, 126], radius=28, fill=LIME)
    draw.text((1010 - pw - 28, 78), pill_text, font=pill_font, fill=NAVY)

    # white card
    card_top, card_bottom = 190, 915
    draw.rounded_rectangle([70, card_top, 1010, card_bottom], radius=44, fill=WHITE)
    draw.rounded_rectangle([70, card_top, 90, card_bottom], radius=10, fill=LIME)  # lime edge
    x0, max_w = 130, 820
    y = card_top + 48

    category = job.get("category")
    if category and category != "Other":
        draw.text((x0, y), str(category).upper(), font=font("semibold", 28), fill=PRIMARY)
        y += 58

    title_font, title_lines = fit(draw, job["title"], "bold", max_w, 3, 84, 44)
    line_h = int(title_font.size * 1.22)
    for line in title_lines:
        draw.text((x0, y), line, font=title_font, fill=NAVY)
        y += line_h
    y += 18

    company_font, company_lines = fit(draw, job["company"], "semibold", max_w, 2, 42, 32)
    for line in company_lines:
        draw.text((x0, y), line, font=company_font, fill=PRIMARY)
        y += int(company_font.size * 1.3)

    if job.get("location"):
        y += 14
        loc_font, loc_lines = fit(draw, job["location"], "regular", max_w - 40, 1, 36, 28)
        draw.ellipse([x0, y + 14, x0 + 18, y + 32], fill=LIME)
        draw.text((x0 + 36, y), loc_lines[0], font=loc_font, fill=SLATE)

    # deadline pill pinned to the bottom of the card
    dl_font = font("semibold", 38)
    dl_text = f"Deadline: {pretty_date(job.get('deadline'))}"
    dw = draw.textlength(dl_text, font=dl_font)
    py = card_bottom - 48 - 78
    draw.rounded_rectangle([x0, py, x0 + dw + 64, py + 78], radius=39, fill=LIME)
    draw.text((x0 + 32, py + 12), dl_text, font=dl_font, fill=NAVY)

    # footer
    draw.text((70, 950), "Read full details & apply", font=font("semibold", 44), fill=WHITE)
    draw.text((70, 1010), site_text, font=font("bold", 34), fill=LIME)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
