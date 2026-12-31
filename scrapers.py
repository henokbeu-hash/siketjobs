"""Collectors. Each one returns a list of {"source_url": ..., "text": ...}.

`skip(url)` is passed in by main.py. It returns True when a link was already
processed, so we do not download it or send it to the AI again.
"""
import datetime as dt
import html as htmllib
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BEUJobsBot/1.0)"}

PALM_BASE = "https://palmjobs.et"
REPORTER_BASE = "https://www.ethiopianreporterjobs.com"
EJH_BASE = "https://ethiojobshub.com"
ELELANA_BASE = "https://elelanajobs.com"
HAHU_BASE = "https://hahu.jobs"
REPORTER_JOBS_BASE = "https://www.ethiopianreporterjobs.com"
# Default sources. Change them without editing code: set the GitHub variable ENABLED_SOURCES,
# for example  hahu,elelanajobs  (the names employers, elelanajobs, hahu, reporterjobs, palmjobs and
# ethiojobshub are websites, every other name is a public Telegram channel).
# Not used: palmjobs and reporterjobs (they refuse the bot), geezjobs_ethiopia (never says how to apply).
DEFAULT_SOURCES = "employers,hahu,elelanajobs,effoyjobs,ethio_job_vacancy1"
MAX_PER_SOURCE = 15
SOURCE_BUDGET_SECONDS = int(os.environ.get("SOURCE_BUDGET_SECONDS", "90") or 90)  # one slow site can never use the whole run

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def fetch(url, quiet=False):
    try:
        r = requests.get(url, headers=HEADERS, timeout=(8, 20))
    except requests.RequestException as e:
        if not quiet:
            print(f"  network error for {url}: {type(e).__name__}")
        return None
    if not r.ok:
        if not quiet:
            print(f"  HTTP {r.status_code} for {url}")
        return None
    return r.text


def fetch_raw(url, timeout=20):
    """Like fetch() but returns the whole response (or None), so the caller can read the status."""
    try:
        return requests.get(url, headers=HEADERS, timeout=(8, timeout))
    except requests.RequestException as e:
        print(f"  network error for {url}: {type(e).__name__}")
        return None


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


def page_to_text(html_text, cut=()):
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
    for marker in cut:  # drop "related jobs", login boxes, footers
        position = body.find(marker)
        if position > 200:
            body = body[:position].strip()
    # keep BOTH: the structured data and the page text (apply details are often only in the text)
    return f"JOB DATA (JSON): {job_data}\n\nPAGE TEXT:\n{body}" if job_data else body


# ---------- Palm Jobs (Next.js site, job links are in the HTML) ----------
def collect_palmjobs(skip):
    # One quick check. If the site refuses us (429/403), stop at once: more requests only make it worse.
    first = fetch_raw(PALM_BASE + "/jobs", timeout=15)
    if first is None or not first.ok:
        code = "no answer" if first is None else f"HTTP {first.status_code}"
        print(f"palmjobs: skipped this run ({code})")
        return []
    ids = []
    pages = [first.text]
    for path in ("/jobs/ethiopia",):
        extra = fetch(PALM_BASE + path, quiet=True)
        if extra:
            pages.append(extra)
    for page in pages:
        for match in re.finditer(r"/jobs/(" + UUID + ")", page):
            if match.group(1) not in ids:
                ids.append(match.group(1))
    print(f"palmjobs: {len(ids)} job links found")
    items = []
    deadline = time.monotonic() + SOURCE_BUDGET_SECONDS
    for job_id in ids:
        if time.monotonic() > deadline:
            print("palmjobs: time budget reached")
            break
        url = f"{PALM_BASE}/jobs/{job_id}"
        if skip(url):
            continue
        response = fetch_raw(url, timeout=20)
        if response is None or response.status_code == 429:
            print("palmjobs: the site says too many requests, stopping")
            break
        if response.ok:
            items.append({"source_url": url, "source_name": "palmjobs.et", "text": page_to_text(response.text)})
        time.sleep(3)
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


# ---------- helpers for the new job websites ----------
PRIVATE_LINK = re.compile(r"\[https?://(?:192\.168|10\.|127\.|localhost)[^\]]*\]")
BOARD_LINK = re.compile(r"\[https?://[^\]\s]*(?:hahu\.jobs|hahujobs|elelanajobs|ethiopianreporterjobs)[^\]\s]*\]", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\d-])(?:\+251|0)[\s-]?[1-9](?:[\s-]?\d){7,8}(?!\d)")


def scrub_links(text):
    """Remove links that point to the job board itself or to private addresses."""
    return BOARD_LINK.sub("", PRIVATE_LINK.sub("", text))


def uniq(values):
    seen, out = set(), []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            out.append(value)
    return out


# ---------- Elelanajobs.com (WordPress, job pages are /job/<slug>/) ----------
ELELANA_JOB = re.compile(r"^https://elelanajobs\.com/job/[^/?#]+/?$")
ELELANA_POST = re.compile(r"^https://elelanajobs\.com/\d{4}/\d{2}/\d{2}/[^/?#]+/?$")
ELELANA_CUT = ("Post navigation", "Recent Jobs", "You may have missed")


def elelana_text(page):
    soup = BeautifulSoup(page, "html.parser")
    for tag in soup(["script", "style", "nav", "aside", "form", "noscript", "footer"]):
        tag.decompose()
    add_link_urls(soup)
    heading = soup.find("h1")
    title = heading.get_text(" ", strip=True) if heading else ""
    root = soup.select_one("div.job_listing, div.single_job_listing, article") or soup.find("main") or soup
    text = re.sub(r"\n\s*\n+", "\n", root.get_text("\n")).strip()
    for marker in ELELANA_CUT:
        position = text.find(marker)
        if position > 200:
            text = text[:position].strip()
    if title and title not in text[:300]:
        text = f"{title}\n{text}"
    return scrub_links(text)


def collect_elelana(skip):
    response = fetch_raw(ELELANA_BASE + "/", timeout=15)
    if response is None or not response.ok:
        code = "no answer" if response is None else f"HTTP {response.status_code}"
        print(f"elelanajobs: skipped this run ({code})")
        return []
    urls = []
    soup = BeautifulSoup(response.text, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"].split("#")[0].split("?")[0]
        if (ELELANA_JOB.match(href) or ELELANA_POST.match(href)) and href not in urls:
            urls.append(href)
    feed = fetch(ELELANA_BASE + "/feed/", quiet=True)  # a few more recent posts, if the feed works
    if feed:
        for post in ejh_parse_feed(feed):
            if ELELANA_POST.match(post["url"]) and post["url"] not in urls:
                urls.append(post["url"])
    print(f"elelanajobs: {len(urls)} job links found")
    items = []
    deadline = time.monotonic() + SOURCE_BUDGET_SECONDS
    for url in urls:
        if time.monotonic() > deadline:
            print("elelanajobs: time budget reached")
            break
        if skip(url):
            continue
        page = fetch(url)
        time.sleep(1.5)
        if not page:
            continue
        text = elelana_text(page)
        if len(text) > 200:
            items.append({"source_url": url, "source_name": "elelanajobs.com", "text": text})
        if len(items) >= MAX_PER_SOURCE:
            break
    print(f"elelanajobs: {len(items)} new")
    return items


# ---------- HaHuJobs (job list pages and job pages are plain HTML) ----------
HAHU_ID = re.compile(r"/jobs/([A-Za-z0-9]{10,24})$")
HAHU_MAX_PAGES = int(os.environ.get("HAHU_MAX_PAGES", "40") or 40)
HAHU_MAX_AGE_DAYS = int(os.environ.get("HAHU_MAX_AGE_DAYS", "3") or 3)
HAHU_MAX_PER_RUN = int(os.environ.get("HAHU_MAX_PER_RUN", "10") or 10)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def hahu_job_ids(soup):
    """Job ids in the order of the page, taken from the 'Read More' links."""
    ids = []
    for a in soup.find_all("a", href=True):
        if not a.get_text(" ", strip=True).lower().startswith("read more"):  # "Read More about <title>"
            continue
        match = HAHU_ID.search(a["href"].split("?")[0].rstrip("/"))
        if match and match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def hahu_cards(page):
    """Return {job_id: card_text} for one list page. Works on the page TEXT: every card starts
    with its own job id on a line of its own, so it does not matter how the HTML is nested."""
    soup = BeautifulSoup(page, "html.parser")
    ids = hahu_job_ids(soup)
    add_link_urls(soup)
    text = soup.get_text("\n")
    lines = [line.strip() for line in text.splitlines()]
    position = {}
    for index, line in enumerate(lines):
        if line in ids and line not in position:
            position[line] = index
    order = sorted(position.items(), key=lambda item: item[1])
    cards = {job_id: "" for job_id in ids}
    for number, (job_id, start) in enumerate(order):
        end = order[number + 1][1] if number + 1 < len(order) else len(lines)
        cards[job_id] = "\n".join(line for line in lines[start:end] if line)[:6000]
    return cards


def hahu_card_info(text):
    """Pull title, company, dates and the employer's contact details out of one card's text."""
    lines = text.splitlines()
    title = ""
    for index, line in enumerate(lines):
        if line.lower().startswith("explore more") and index + 1 < len(lines):
            title = lines[index + 1]  # the title comes right after the company block
            break
    company = ""
    for index, line in enumerate(lines):
        if line.lower() in ("n.a", "save") or DATE.fullmatch(line) or EMAIL.fullmatch(line.strip("[]() ")):
            continue
        if index >= 3 and "hiring organization" not in line.lower() and "[" not in line and len(line) > 2:
            company = line
            break
    dates = DATE.findall(text)
    deadline = dates[0] if dates else ""
    posted = dates[1] if len(dates) > 1 else ""
    emails = [e for e in uniq(EMAIL.findall(text)) if "hahu" not in e.lower()]
    phones = uniq(p.strip() for p in PHONE.findall(text))
    return {"title": title, "company": company, "deadline": deadline, "posted": posted,
            "emails": emails, "phones": phones}


def hahu_age_days(posted):
    try:
        day = dt.date.fromisoformat(posted)
    except ValueError:
        return 0  # no posted date: treat as new
    return (dt.datetime.now(dt.timezone.utc).date() - day).days


OTHER_BOARDS = re.compile(r"geez\s?jobs|ethio\s?jobs|palm\s?jobs|elelana|harmee\s?jobs|reporter\s?jobs|effoy", re.I)


def hahu_text(card, info):
    """The card on the list page has the full text; the job page itself only shows a short part."""
    body = card[card.lower().find("explore more") + len("explore more"):]
    body = re.split(r"\nread more", body, flags=re.I)[0].strip()
    lines = [info["title"], f"Employer: {info['company']}" if info["company"] else "",
             f"Deadline: {info['deadline']}" if info["deadline"] else "",
             f"Employer email: {', '.join(info['emails'])}" if info["emails"] else "",
             f"Employer phone: {', '.join(info['phones'])}" if info["phones"] else ""]
    head = "\n".join(line for line in lines if line)
    return scrub_links(f"{head}\n\n{body}")


def collect_hahu(skip):
    started = time.monotonic()
    response = fetch_raw(HAHU_BASE + "/jobs?page=1", timeout=20)
    if response is None or not response.ok:
        code = "no answer" if response is None else f"HTTP {response.status_code}"
        print(f"hahu: skipped this run ({code})")
        return []
    pages = [response.text]
    last = 1
    soup = BeautifulSoup(response.text, "html.parser")
    for a in soup.find_all("a", href=True):
        match = re.search(r"jobs\?page=(\d+)$", a["href"])
        if match:
            last = max(last, int(match.group(1)))
    last = min(last, HAHU_MAX_PAGES)
    # the list is sorted by deadline, so new jobs can be on any page: read the pages 4 at a time
    urls = [f"{HAHU_BASE}/jobs?page={number}" for number in range(2, last + 1)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for page in pool.map(lambda u: fetch(u, quiet=True), urls):
            if page:
                pages.append(page)
    print(f"hahu: read {len(pages)} list pages in {time.monotonic() - started:.0f}s")

    own = {name.lower() for _, _, name in EMPLOYERS}  # these come straight from the employer
    candidates, seen, no_contact = [], set(), 0
    for page in pages:
        for job_id, card in hahu_cards(page).items():
            if job_id in seen:
                continue
            seen.add(job_id)
            info = hahu_card_info(card)
            age = hahu_age_days(info["posted"])
            if age > HAHU_MAX_AGE_DAYS or info["company"].lower() in own:
                continue
            if OTHER_BOARDS.search(" ".join([info["company"], *info["emails"]])):
                continue  # posted there by another job board
            if not (info["emails"] or info["phones"]):
                no_contact += 1
                continue
            candidates.append((f"{HAHU_BASE}/jobs/{job_id}", age, info, card))
    candidates.sort(key=lambda c: c[1])  # newest first
    print(f"hahu: {len(seen)} jobs read, {len(candidates)} from the last {HAHU_MAX_AGE_DAYS} days with the "
          f"employer's own contact ({no_contact} without contact)")
    if not seen:
        print("hahu: WARNING no jobs could be read, the site's layout may have changed")

    items, per_company = [], {}
    deadline = time.monotonic() + SOURCE_BUDGET_SECONDS
    for url, _, info, card in candidates:
        if len(items) >= HAHU_MAX_PER_RUN or time.monotonic() > deadline:
            break
        company = info["company"].lower()
        if per_company.get(company, 0) >= 2 or skip(url):  # not many jobs of one employer at once
            continue
        text = hahu_text(card, info)
        if len(text) > 200:
            items.append({"source_url": url, "source_name": "hahu.jobs", "text": text})
            per_company[company] = per_company.get(company, 0) + 1
    print(f"hahu: {len(items)} new")
    return items


# ---------- Ethiopian Reporter Jobs (WordPress job plugin, job pages are /jobs/<number>/) ----------
REPORTER_CUT = ("Similar Jobs", "Related Jobs", "Share this", "Login to your account", "Career Advice")


def collect_reporterjobs(skip):
    response = fetch_raw(REPORTER_JOBS_BASE + "/", timeout=15)
    if response is None or not response.ok:
        code = "no answer" if response is None else f"HTTP {response.status_code}"
        print(f"reporterjobs: skipped this run ({code})")
        return []
    page = htmllib.unescape(response.text)
    ids = []
    match = re.search(r'"post__in"\s*:\s*\[([^\]]*)\]', page)  # all published job ids, newest first
    if match:
        ids = re.findall(r"\d{4,8}", match.group(1))
    for found in re.findall(r"/jobs/(\d{4,8})/", page):  # fallback: the links on the home page
        if found not in ids:
            ids.append(found)
    ids = ids[:60]
    print(f"reporterjobs: {len(ids)} job ids found")
    items = []
    deadline = time.monotonic() + SOURCE_BUDGET_SECONDS
    for job_id in ids:
        if time.monotonic() > deadline:
            print("reporterjobs: time budget reached")
            break
        url = f"{REPORTER_JOBS_BASE}/jobs/{job_id}/"
        if skip(url):
            continue
        job_page = fetch(url, quiet=True)
        time.sleep(1.5)
        if not job_page:
            continue
        text = scrub_links(page_to_text(job_page, cut=REPORTER_CUT))
        if len(text) > 200:
            items.append({"source_url": url, "source_name": "ethiopianreporterjobs.com", "text": text})
        if len(items) >= MAX_PER_SOURCE:
            break
    print(f"reporterjobs: {len(items)} new")
    return items


# ---------- Employers' own career pages (public job feeds of Greenhouse, Lever and Ashby) ----------
# The employer publishes these jobs itself, so the apply link always goes to the employer.
# (system, name in the web address, employer name). Add more employers here.
EMPLOYERS = [
    ("greenhouse", "oneacrefund", "One Acre Fund"),
    ("greenhouse", "canonical", "Canonical"),
    ("ashby", "supabase", "Supabase"),
    ("ashby", "oyster", "Oyster"),
    ("lever", "superside", "Superside"),
    ("lever", "toptal", "Toptal"),
]
EMPLOYER_FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
}
MAX_REMOTE_PER_RUN = int(os.environ.get("MAX_REMOTE_PER_RUN", "2") or 2)  # remote jobs never fill the site
REMOTE_MAX_AGE_DAYS = 30
IN_ETHIOPIA = re.compile(r"ethiopia|addis ababa", re.I)
# Only places that clearly include Ethiopia. "EMEA" or "Remote - US" is not enough.
OPEN_TO_ALL = re.compile(r"worldwide|anywhere|\bglobal\b|(?:home based|remote)\W+africa", re.I)


def employer_jobs(system, data):
    """The three feeds in one shape: title, place, url, date, text."""
    if system == "greenhouse":
        return [{"title": j["title"], "place": j["location"]["name"], "url": j["absolute_url"],
                 "date": j.get("first_published") or j.get("updated_at") or "",
                 "text": html_to_plain(htmllib.unescape(j.get("content") or ""))} for j in data["jobs"]]
    if system == "lever":
        return [{"title": j["text"], "place": (j.get("categories") or {}).get("location") or "",
                 "url": j["hostedUrl"],
                 "date": dt.datetime.fromtimestamp(j.get("createdAt", 0) / 1000, dt.timezone.utc).isoformat(),
                 "text": "\n".join([j.get("descriptionPlain") or ""]
                                   + [f"{part['text']}\n{html_to_plain(part['content'])}"
                                      for part in j.get("lists") or []])} for j in data]
    return [{"title": j["title"], "place": j.get("location") or "", "url": j["jobUrl"],
             "date": j.get("publishedAt") or "", "text": j.get("descriptionPlain") or ""}
            for j in data["jobs"] if j.get("isListed", True)]


def collect_employers(skip):
    local, remote = [], []
    oldest = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=REMOTE_MAX_AGE_DAYS)).date().isoformat()
    for system, board, employer in EMPLOYERS:
        response = fetch_raw(EMPLOYER_FEEDS[system].format(board))
        try:
            jobs = employer_jobs(system, response.json()) if response is not None and response.ok else []
        except (ValueError, KeyError, TypeError) as e:
            print(f"employers: {employer} could not be read ({type(e).__name__})")
            continue
        found = []
        for job in sorted(jobs, key=lambda j: j["date"], reverse=True):
            here = bool(IN_ETHIOPIA.search(job["place"]))
            if not here and not (OPEN_TO_ALL.search(job["place"]) and job["date"][:10] >= oldest):
                continue
            place = job["place"].strip() if here else "Remote (Worldwide)"
            if len(place) > 60:  # a long list of countries
                place = "Ethiopia and other countries"
            found.append((here, {
                "source_url": job["url"], "source_name": f"employer:{employer}",
                "apply_link": job["url"], "location": place,
                "text": f"{job['title']}\nEmployer: {employer}\nLocation: {place}\n"
                        f"Apply online: {job['url']}\n\n{job['text']}"}))
        print(f"employers: {employer}: {len(found)} open to people in Ethiopia")
        local += [item for here, item in found if here]
        remote.append([item for here, item in found if not here])
    items = []
    for item in local:
        if len(items) < MAX_PER_SOURCE and not skip(item["source_url"]):
            items.append(item)
    # one remote job per employer in turn, so one big employer cannot fill the site
    count = 0
    for item in (i for group in zip_longest(*remote) for i in group if i):
        if count >= MAX_REMOTE_PER_RUN:
            break
        if not skip(item["source_url"]):
            items.append(item)
            count += 1
    print(f"employers: {len(items)} new ({count} remote)")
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
        print(f"--- {name} ---", flush=True)
        if name == "palmjobs":
            lists.append(collect_palmjobs(skip))
        elif name == "ethiojobshub":
            lists.append(collect_ethiojobshub(skip))
        elif name == "elelanajobs":
            lists.append(collect_elelana(skip))
        elif name == "hahu":
            lists.append(collect_hahu(skip))
        elif name == "employers":
            lists.append(collect_employers(skip))
        elif name == "reporterjobs":
            lists.append(collect_reporterjobs(skip))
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

    print("\n=== new websites ===")
    page = show(ELELANA_BASE + "/", lines=0)
    if page:
        soup = BeautifulSoup(page, "html.parser")
        links = {a["href"].split("#")[0].split("?")[0] for a in soup.find_all("a", href=True)}
        print("   elelana job links:", len([u for u in links if ELELANA_JOB.match(u) or ELELANA_POST.match(u)]))
    page = show(HAHU_BASE + "/jobs?page=1", lines=0)
    if page:
        cards = hahu_cards(page)
        print("   hahu job cards on page 1:", len(cards), "| with a posted date:",
              len([t for t in cards.values() if len(DATE.findall(t)) > 1]))
        for job_id, text in list(cards.items())[:3]:
            print("   sample:", job_id, hahu_card_info(text))
    page = show(REPORTER_JOBS_BASE + "/", lines=0)
    if page:
        found = re.search(r'"post__in"\s*:\s*\[([^\]]*)\]', htmllib.unescape(page))
        print("   reporter job ids in the home page data:", len(re.findall(r"\d{4,8}", found.group(1))) if found else 0)

    for channel in [n for n in enabled_sources()
                    if n not in ("palmjobs", "ethiojobshub", "elelanajobs", "hahu", "reporterjobs", "employers")]:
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
