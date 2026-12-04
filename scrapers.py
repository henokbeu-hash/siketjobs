"""Collectors. Each one returns a list of {"source_url": ..., "text": ...}.

`skip(url)` is passed in by main.py. It returns True when a link was already
processed, so we do not download it or send it to the AI again.
"""
import json
import os
import re
import time
from itertools import zip_longest

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BEUJobsBot/1.0)"}

PALM_BASE = "https://palmjobs.et"
REPORTER_BASE = "https://www.ethiopianreporterjobs.com"
# Default sources. Change them without editing code: set the GitHub variable ENABLED_SOURCES,
# for example  palmjobs,ethio_job_vacancy1  ("palmjobs" is the website, every other name is
# a public Telegram channel).
DEFAULT_SOURCES = "palmjobs,ethio_job_vacancy1,geezjobs_ethiopia"
MAX_PER_SOURCE = 15

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def fetch(url, quiet=False):
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
    except requests.RequestException as e:
        if not quiet:
            print(f"  network error for {url}: {type(e).__name__}")
        return None
    if not r.ok:
        if not quiet:
            print(f"  HTTP {r.status_code} for {url}")
        return None
    return r.text


def page_to_text(html_text):
    """Return clean text of a job page. Uses JSON-LD JobPosting data when present."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return json.dumps(item, ensure_ascii=False)
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    return re.sub(r"\n\s*\n+", "\n", soup.get_text("\n")).strip()


# ---------- Palm Jobs (Next.js site, job links are in the HTML) ----------
def collect_palmjobs(skip):
    ids = []
    for path in ("/jobs", "/jobs/ethiopia", "/"):
        page = fetch(PALM_BASE + path)
        if not page:
            continue
        for match in re.finditer(r"/jobs/(" + UUID + ")", page):
            if match.group(1) not in ids:
                ids.append(match.group(1))
    print(f"palmjobs: {len(ids)} job links found")
    items = []
    for job_id in ids:
        url = f"{PALM_BASE}/jobs/{job_id}"
        if skip(url):
            continue
        page = fetch(url)
        if page:
            items.append({"source_url": url, "source_name": "palmjobs.et", "text": page_to_text(page)})
        time.sleep(1)
        if len(items) >= MAX_PER_SOURCE:
            break
    print(f"palmjobs: {len(items)} new")
    return items


# ---------- Public Telegram channels (web preview page, no login) ----------
def collect_telegram(channel, skip):
    page = fetch(f"https://t.me/s/{channel}")
    if not page:
        return []
    soup = BeautifulSoup(page, "html.parser")
    items = []
    for msg in soup.select("div.tgme_widget_message"):
        post = msg.get("data-post")  # looks like channelname/1234
        body = msg.select_one("div.tgme_widget_message_text")
        if not post or not body:
            continue
        url = f"https://t.me/{post}"
        if skip(url):
            continue
        text = body.get_text("\n").strip()
        if len(text) < 80:  # too short to be a vacancy
            continue
        links = [a["href"] for a in body.find_all("a", href=True) if a["href"].startswith("http")]
        if links:
            text += "\nLinks: " + " ".join(links[:5])
        items.append({"source_url": url, "source_name": f"telegram:{channel}", "text": text})
    items = items[::-1][:MAX_PER_SOURCE]  # newest first
    print(f"telegram {channel}: {len(items)} new")
    return items


def enabled_sources():
    raw = os.environ.get("ENABLED_SOURCES") or DEFAULT_SOURCES
    return [name.strip().lstrip("@") for name in raw.split(",") if name.strip()]


def collect_all(skip):
    names = enabled_sources()
    print("Sources:", ", ".join(names))
    lists = []
    for name in names:
        if name == "palmjobs":
            lists.append(collect_palmjobs(skip))
        else:
            lists.append(collect_telegram(name, skip))
    # mix the sources so one source cannot use all the AI calls of a run
    mixed = [item for group in zip_longest(*lists) for item in group if item]
    print(f"Total new texts: {len(mixed)}")
    return mixed


# ---------- Probe: look at the sources, no AI, no posting ----------
def show(url, lines=6):
    print(f"\n--- {url}")
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
    except requests.RequestException as e:
        print("   network error:", type(e).__name__)
        return None
    print(f"   HTTP {r.status_code}, {len(r.text)} characters")
    for line in r.text.strip().splitlines()[:lines]:
        print("   |", line[:200])
    return r.text


def probe():
    print("=== PROBE: only looking, nothing is saved or posted ===")

    page = show(PALM_BASE + "/jobs", lines=0)
    if page:
        print("   job links found:", len(set(re.findall(r"/jobs/(" + UUID + ")", page))))
    show(PALM_BASE + "/robots.txt")

    for channel in [n for n in enabled_sources() if n != "palmjobs"]:
        page = show(f"https://t.me/s/{channel}", lines=0)
        if page:
            print("   messages found:", page.count("tgme_widget_message_wrap"))

    for path in (
        "/robots.txt",
        "/sitemap_index.xml",
        "/wp-sitemap.xml",
        "/job-sitemap.xml",
        "/sitemap.xml",
        "/llms.txt",
        "/wp-json/wp/v2/job?per_page=3",
    ):
        show(REPORTER_BASE + path, lines=8)
