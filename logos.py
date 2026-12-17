"""Employer logo badges for the job cards.

Lookup order (the first that works wins):
 1. assets/logos/<company-slug>.png  (also .jpg .jpeg .webp)  <- files you add by hand
 2. the employer's OWN website: apple-touch-icon / site icon, found from the official
    apply link or the official apply email (never gmail, job boards or social media)
 3. a clean 2-letter monogram in Siket Jobs colors

Nothing here can break a card: every problem falls back to the monogram.
"""
import io
import ipaddress
import os
import re
import socket
import time
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO_DIR = os.path.join(HERE, "assets", "logos")
UA = {"User-Agent": "Mozilla/5.0 (compatible; BEUJobsBot/1.0)"}

FETCH_TIMEOUT = 3      # seconds for every single request
TOTAL_BUDGET = 8       # seconds for the whole lookup of one employer
MAX_BYTES = 1_500_000  # never download more than this
MIN_SIDE = 96          # smaller icons (16px favicons) look blurry, skip them

# Domains that are NOT the employer's own website
SKIP_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com",
    "live.com", "icloud.com", "proton.me", "protonmail.com", "aol.com",
    "ethiotalent.com", "ethiojobshub.com", "etcareers.com", "palmjobs.et", "ethiojobs.net",
    "ethiojobs.com", "ethiopianreporterjobs.com", "geezjobs.com", "geezjobs.net", "hahu.jobs",
    "hahujobs.com", "jobsinethiopia.net",
    "t.me", "telegram.me", "telegram.org", "facebook.com", "fb.com", "instagram.com",
    "linkedin.com", "x.com", "twitter.com", "youtube.com", "tiktok.com", "wa.me",
    "whatsapp.com", "bit.ly", "tinyurl.com", "goo.gl", "forms.gle", "google.com",
    "docs.google.com", "drive.google.com", "typeform.com", "jotform.com", "surveymonkey.com",
    "workable.com", "lever.co", "greenhouse.io", "myworkdayjobs.com", "smartrecruiters.com",
    "bamboohr.com", "recruitee.com", "taleo.net", "successfactors.com", "icims.com",
    "teamtailor.com", "wixsite.com", "blogspot.com", "wordpress.com", "weebly.com",
}
HOST_PREFIXES = ("www.", "careers.", "career.", "jobs.", "hr.", "apply.", "recruitment.",
                 "vacancy.", "vacancies.", "talent.", "portal.", "mail.")

LEGAL_WORDS = {"sc", "s", "c", "plc", "ltd", "limited", "llc", "inc", "pvt", "private",
               "share", "company", "co", "corp", "corporation", "gmbh", "nv", "pl"}
GENERIC_END = {"group", "holdings", "holding", "ethiopia", "et", "international"}
STOP_WORDS = {"of", "the", "and", "for", "in", "at"}

_cache = {}


# ---------- names ----------
def name_words(name):
    text = re.sub(r"\(.*?\)", " ", name or "")
    text = text.lower().replace("&", " and ")
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    while words and words[-1] in LEGAL_WORDS:
        words.pop()
    return words


def company_slug(name):
    return "-".join(name_words(name))


def slug_candidates(name):
    words = name_words(name)
    out = []
    if words:
        out.append("-".join(words))
    trimmed = list(words)
    while trimmed and trimmed[-1] in GENERIC_END:
        trimmed.pop()
    if trimmed and trimmed != words:
        out.append("-".join(trimmed))
    return out


def initials(name):
    words = [w for w in name_words(name) if w not in STOP_WORDS]
    if not words:
        return "SJ"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


# ---------- 1. local folder ----------
def local_logo(name):
    if not os.path.isdir(LOGO_DIR):
        return None
    files = {os.path.splitext(f)[0].lower(): f for f in os.listdir(LOGO_DIR)
             if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))}
    for slug in slug_candidates(name):
        if slug in files:
            try:
                return Image.open(os.path.join(LOGO_DIR, files[slug])).convert("RGBA")
            except OSError:
                return None
    return None


# ---------- 2. employer website ----------
def clean_domain(host):
    host = (host or "").lower().strip()
    changed = True
    while changed:
        changed = False
        for prefix in HOST_PREFIXES:
            if host.startswith(prefix) and host.count(".") >= 2:
                host = host[len(prefix):]
                changed = True
    return host


def is_skipped(domain):
    return any(domain == s or domain.endswith("." + s) for s in SKIP_DOMAINS)


def employer_domain(job):
    hosts = []
    link = job.get("official_apply_link")
    if link:
        hosts.append(urlparse(link if "://" in link else "http://" + link).hostname)
    email = job.get("official_apply_email")
    if email and "@" in email:
        hosts.append(email.split("@")[1])
    for host in hosts:
        domain = clean_domain(host)
        if domain and "." in domain and not is_skipped(domain):
            return domain
    return None


def is_public_host(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0]).is_global for i in infos)


def safe_get(url, deadline):
    """GET with a short timeout, a size limit, and no hops to private addresses."""
    for _ in range(4):
        if time.time() > deadline:
            return None
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        if not is_public_host(parsed.hostname):
            return None
        try:
            r = requests.get(url, headers=UA, timeout=FETCH_TIMEOUT, stream=True,
                             allow_redirects=False)
        except requests.RequestException:
            return None
        if r.status_code in (301, 302, 303, 307, 308):
            location = r.headers.get("Location")
            r.close()
            if not location:
                return None
            url = urljoin(url, location)
            continue
        if r.status_code != 200:
            r.close()
            return None
        data = b""
        for chunk in r.iter_content(65536):
            data += chunk
            if len(data) > MAX_BYTES:
                r.close()
                return None
        return r.headers.get("Content-Type", ""), data, url
    return None


def decode_icon(data):
    """Return an RGBA image if it is sharp enough and not extremely wide/tall."""
    if data[:200].lstrip().lower().startswith((b"<svg", b"<?xml")):
        return None  # SVG is not supported
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
        image = image.convert("RGBA")
    except Exception:
        return None
    w, h = image.size
    if min(w, h) < MIN_SIDE or not (0.5 <= w / h <= 2.0):
        return None
    return image


def icon_size(link):
    match = re.match(r"(\d+)x(\d+)", (link.get("sizes") or "").lower())
    return int(match.group(1)) if match else 0


def fetch_site_logo(domain):
    deadline = time.time() + TOTAL_BUDGET
    base, urls = None, []
    for host in (domain, "www." + domain):
        got = safe_get(f"https://{host}/", deadline)
        if got:
            base = got[2]
            soup = BeautifulSoup(got[1].decode("utf-8", "ignore"), "html.parser")
            found = []
            for link in soup.find_all("link", href=True):
                rel = " ".join(link.get("rel", [])).lower()
                if "apple-touch-icon" in rel:
                    found.append((3, icon_size(link), urljoin(base, link["href"])))
                elif "icon" in rel:
                    found.append((2, icon_size(link), urljoin(base, link["href"])))
            for meta in soup.find_all("meta", attrs={"property": "og:logo"}):
                if meta.get("content"):
                    found.append((3, 0, urljoin(base, meta["content"])))
            found.sort(key=lambda item: (item[0], item[1]), reverse=True)
            urls = [item[2] for item in found]
            break
    if base:
        urls.append(urljoin(base, "/apple-touch-icon.png"))
    for url in list(dict.fromkeys(urls))[:5]:
        got = safe_get(url, deadline)
        if got:
            image = decode_icon(got[1])
            if image is not None:
                return image
    return None


# ---------- 3. badge drawing ----------
def rounded(size, radius, fill):
    badge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(badge).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=fill)
    return badge


def logo_badge(logo, size):
    """White rounded square with the logo fitted inside (no stretching)."""
    radius = size // 5
    badge = rounded(size, radius, (255, 255, 255, 255))
    pad = int(size * 0.12)
    inner = size - 2 * pad
    logo = logo.copy()
    logo.thumbnail((inner, inner), Image.LANCZOS)
    badge.alpha_composite(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    mask = rounded(size, radius, (255, 255, 255, 255)).split()[3]
    badge.putalpha(mask)
    ImageDraw.Draw(badge).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius,
                                            outline=(226, 232, 240, 255), width=2)
    return badge


def monogram_badge(name, size):
    import card  # imported here because card.py also imports this module

    palette = [(card.PRIMARY, card.WHITE), (card.NAVY, card.LIME),
               (card.LIME, card.NAVY), ((10, 127, 169), card.WHITE)]
    bg, fg = palette[sum(ord(c) for c in company_slug(name)) % len(palette)]
    badge = rounded(size, size // 5, bg + (255,))
    draw = ImageDraw.Draw(badge)
    fnt = card.font("bold", int(size * 0.42))
    letters = initials(name)
    box = draw.textbbox((0, 0), letters, font=fnt)
    draw.text(((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1]),
              letters, font=fnt, fill=fg)
    return badge


def get_badge(job, size):
    """Return (badge image, where the logo came from)."""
    name = job.get("company") or ""
    try:
        logo = local_logo(name)
        if logo is not None:
            return logo_badge(logo, size), "local file"
        domain = employer_domain(job)
        if domain:
            if domain not in _cache:
                _cache[domain] = fetch_site_logo(domain)
            if _cache[domain] is not None:
                return logo_badge(_cache[domain], size), f"website {domain}"
    except Exception as e:  # never break a card because of a logo
        print("Logo problem:", type(e).__name__, e)
    return monogram_badge(name, size), "monogram"
