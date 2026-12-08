"""Collectors. Each one returns a list of {"source_url": ..., "text": ...}.

`skip(url)` is passed in by main.py. It returns True when a link was already
processed, so we do not download it or send it to the AI again.
"""
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from itertools import zip_longest
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BEUJobsBot/1.0)"}

PALM_BASE = "https://palmjobs.et"
REPORTER_BASE = "https://www.ethiopianreporterjobs.com"
EJH_BASE = "https://ethiojobshub.com"
# Default sources. Change them without editing code: set the GitHub variable ENABLED_SOURCES,
# for example  ethiojobshub,palmjobs  ("ethiojobshub" and "palmjobs" are websites, every
# other name is a public Telegram channel).
DEFAULT_SOURCES = "ethiojobshub,palmjobs,ethio_job_vacancy1,geezjobs_ethiopia"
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


def add_link_urls(node):
    """get_text() drops the address of a link ("Apply here"). Put it back in the text."""
    for a in node.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:"):
            href = href[7:].split("?")[0]
        elif not href.lower().startswith("http"):
            continue
        label = a.get_text(" ", strip=True)
        if href and href not in label:
            a.replace_with(f"{label} [{href}] ")


def page_to_text(html_text):
    """Return clean text of a job page. Uses JSON-LD JobPosting data when present."""
    soup = BeautifulSoup(html_text, "html.parser")
    job_data = None
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                job_data = json.dumps(item, ensure_ascii=False)
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    add_link_urls(soup)
    body = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n")).strip()
    # keep BOTH: the structured data and the page text (apply details are often only in the text)
    return f"JOB DATA (JSON): {job_data}\n\nPAGE TEXT:\n{body}" if job_data else body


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


# ---------- EthioJobsHub (WordPress: RSS feed first, then the HTML list) ----------
# The site has a hidden "imunify-bot-check" link at the bottom of every page. It is a trap
# for crawlers that follow every link. We only follow real post links, never that one.
EJH_NOT_POSTS = {"about", "contact", "terms-of-service", "privacy-policy", "jobs", "feed",
                 "category", "tag", "page", "author", "search"}
EJH_CUT_MARKERS = ("Related Jobs", "Post navigation", "LIVE ON ETCAREERS")


def ejh_is_post(url):
    parsed = urlparse(url)
    if parsed.netloc.lower().replace("www.", "") != "ethiojobshub.com":
        return False
    path = parsed.path.strip("/")
    if not path or "/" in path:  # posts look like /some-job-title/
        return False
    return path not in EJH_NOT_POSTS and not path.startswith("wp-") and "imunify" not in path


def cut_markers(text):
    for marker in EJH_CUT_MARKERS:
        position = text.find(marker)
        if position > 200:
            text = text[:position]
    return text.strip()


def html_to_plain(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "nav", "aside", "form", "noscript"]):
        tag.decompose()
    add_link_urls(soup)
    return re.sub(r"\n\s*\n+", "\n", soup.get_text("\n")).strip()


def ejh_parse_feed(xml_text):
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    ns = {"content": "http://purl.org/rss/1.0/modules/content/"}
    posts = []
    for item in root.iter("item"):
        url = (item.findtext("link") or "").strip()
        if url:
            body = item.findtext("content:encoded", namespaces=ns) or item.findtext("description") or ""
            posts.append({"url": url, "title": (item.findtext("title") or "").strip(), "html": body})
    return posts


def ejh_article_text(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    body = None
    for selector in ("div.entry-content", "article .entry-content", "div.post-content", "article", "main"):
        body = soup.select_one(selector)
        if body:
            break
    if body is None:
        return None
    for tag in body(["script", "style", "nav", "aside", "form", "noscript"]):
        tag.decompose()
    add_link_urls(body)
    text = cut_markers(re.sub(r"\n\s*\n+", "\n", body.get_text("\n")))
    heading = soup.find("h1")
    return f"{heading.get_text(' ', strip=True) if heading else ''}\n{text}".strip()


def collect_ethiojobshub(skip):
    posts = []
    feed = fetch(EJH_BASE + "/feed/", quiet=True)
    if feed:
        posts = ejh_parse_feed(feed)
        print(f"ethiojobshub: {len(posts)} posts in the RSS feed")
    if not posts:  # feed blocked or missing: read the normal list pages
        for path in ("/", "/jobs/"):
            page = fetch(EJH_BASE + path)
            if not page:
                continue
            soup = BeautifulSoup(page, "html.parser")
            for link in soup.select("h2 a[href], h3 a[href]"):
                url = link["href"].split("#")[0]
                if ejh_is_post(url) and url not in [p["url"] for p in posts]:
                    posts.append({"url": url, "title": link.get_text(" ", strip=True), "html": ""})
        print(f"ethiojobshub: {len(posts)} posts on the list pages")
    if not posts:
        print("ethiojobshub: no posts found (the site may be blocking this server, or its layout changed)")
        return []

    items = []
    for post in posts:
        url = post["url"]
        if not ejh_is_post(url) or skip(url):
            continue
        text = None
        if len(post["html"]) > 400:  # the feed has the full text
            text = cut_markers(html_to_plain(post["html"]))
            text = f"{post['title']}\n{text}"
        else:
            page = fetch(url)
            text = ejh_article_text(page) if page else None
            time.sleep(1.5)
        if text and len(text) > 150:
            items.append({"source_url": url, "source_name": "ethiojobshub.com", "text": text})
        if len(items) >= MAX_PER_SOURCE:
            break
    print(f"ethiojobshub: {len(items)} new")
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
        add_link_urls(body)
        text = body.get_text("\n").strip()
        if len(text) < 80:  # too short to be a vacancy
            continue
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
        elif name == "ethiojobshub":
            lists.append(collect_ethiojobshub(skip))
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

    print("\n=== ethiojobshub (we never open its imunify-bot-check link) ===")
    show(EJH_BASE + "/robots.txt", lines=12)
    feed = show(EJH_BASE + "/feed/", lines=4)
    if feed:
        print("   posts in feed:", len(ejh_parse_feed(feed)))
    page = show(EJH_BASE + "/", lines=0)
    if page:
        soup = BeautifulSoup(page, "html.parser")
        links = {a["href"].split("#")[0] for a in soup.select("h2 a[href], h3 a[href]")}
        print("   post links on the home page:", len([u for u in links if ejh_is_post(u)]))

    for channel in [n for n in enabled_sources() if n not in ("palmjobs", "ethiojobshub")]:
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
