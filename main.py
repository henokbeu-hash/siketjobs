"""Siket Jobs bot - version 2.

Flow: collect text -> Gemini rewrites it as clean JSON -> Python cleans and checks it
-> Supabase saves it (and stops duplicates) -> Telegram gets a branded image card with
ONE link to our own website. The official employer apply link/email is saved for the
website only, and aggregator links never leave this script.

MODE=test   sample texts, NO Supabase. Cards go to the test channel (use only while
            the channel is private).
MODE=probe  only look at the sources.
MODE=live   collect, save and post.
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from html import escape
from urllib.parse import urlparse

import requests

import card

# ---------- Settings (secrets come from GitHub Secrets) ----------
TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHANNEL_ID"]
SB_URL = os.environ["SUPABASE_URL"].rstrip("/")
SB_KEY = os.environ["SUPABASE_KEY"]
GEMINI_KEY = os.environ["GEMINI_API_KEY"]
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "")  # optional: your own chat for error alerts
SITE_URL = (os.environ.get("SITE_URL") or "https://siketjobs.et").rstrip("/")
AUTO_PUBLISH = os.environ.get("AUTO_PUBLISH", "false").lower() == "true"
MODE = os.environ.get("MODE", "test")

MODELS = [
    m.strip()
    for m in os.environ.get(
        "GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash"
    ).split(",")
    if m.strip()
]

MAX_POSTS_PER_RUN = 10
MAX_AI_CALLS_PER_RUN = 15  # protects the free AI limit; the rest waits for the next run
MAX_JOBS_PER_POST = 15  # one announcement (for example a bank) can list many positions
MAX_TEXT_CHARS = 16000  # long posts keep their START and their END (apply details are at the end)

# Application portals that real employers use. These links are ALLOWED and saved as the
# official apply link, even if a similar site would be blocked.
ALLOWED_PORTALS = ["ethiotalent.com"]

CATEGORIES = [
    "Banking & Finance", "Information Technology", "Engineering", "Healthcare",
    "Education", "NGO & Development", "Marketing & Sales", "Administration", "Other",
]
JOB_TYPES = ["Full-time", "Part-time", "Contract", "Internship", "Volunteer"]

# Links from these domains are NEVER saved or posted. Add more here any time.
BLOCKED_DOMAINS = [
    "ethiojobs.net", "ethiojobs.com", "ethiopianreporterjobs.com", "palmjobs.et",
    "geezjobs.com", "geezjobs.net", "hahu.jobs", "hahujobs.com", "jobsinethiopia.net",
    "t.me", "telegram.me", "telegram.org", "facebook.com", "fb.com", "instagram.com",
    "bit.ly", "tinyurl.com", "wa.me", "whatsapp.com",
    "ethiojobshub.com", "etcareers.com",
]
# Names of other job boards are removed from any text.
BLOCKED_NAMES = [
    "ethiojobs", "palm jobs", "palmjobs", "geez jobs", "geezjobs",
    "ethiopian reporter jobs", "ethiopianreporterjobs", "hahu jobs", "hahujobs",
    "ethiojobshub", "ethio jobs hub", "etcareers", "et careers",
]
SCAM_WORDS = [
    "registration fee", "processing fee", "pay a fee", "send money",
    "deposit required", "pay to apply",
]

SB_HEADERS = {"apikey": SB_KEY, "Content-Type": "application/json"}

PROMPT = """You are the editor of Siket Jobs, a clean and trusted job site in Ethiopia.
Read the vacancy text below. It can announce ONE position or SEVERAL positions (for
example a bank listing many roles). Return ONLY one JSON object like {"jobs": [ ... ]}
with ONE entry per position (maximum 15). If the text is not a vacancy, return {"jobs": []}.

Each entry has these keys:
is_job: true
title: short professional job title, in English
company: the employer's name
location: the place of work of THIS position (branch, district or city), or null
deadline: closing date as YYYY-MM-DD, or null
category: exactly one of: __CATEGORIES__
job_type: exactly one of: __JOB_TYPES__, or null
summary: ONE clear sentence (max 30 words) about the role
full_description: 2 to 4 sentences about the role and the employer, in your own words
responsibilities: main duties, one per line, each line starting with "- ", or null
requirements: qualifications and experience of THIS position, one per line, each line
  starting with "- ", or null
how_to_apply: the employer's COMPLETE application method, or null if the text gives none.
  Keep EVERY real detail exactly as written, in a neat list with one item per line:
  full physical address (city, sub-city, building, floor, room, lift or door number),
  P.O. Box, phone numbers, email, application link, required documents and number of
  copies, dates and times. Never shorten it. Never replace real details with generic
  phrases such as "follow the standard procedure" or "submit your application before the
  deadline". For several positions, give the details that apply to THIS position.
official_apply_link: the EMPLOYER's own application web address (keep the full link
  exactly, including its path), or null
official_apply_email: the EMPLOYER's own application email address, or null

Writing rules:
- Rewrite everything in your own clear, professional, friendly English. Never copy
  sentences from the text. Translate Amharic to English; keep names of people,
  companies and places as they are. The one exception is how_to_apply: keep its real
  details exactly.
- Do not invent anything. Use null when the text does not say it.
- Remove hashtags, emojis, @usernames, Telegram channel names, "join us" lines, ads,
  and any mention of job boards or other websites that only republish vacancies
  (also ignore "related jobs" lists and partner banners).
- official_apply_link and official_apply_email must belong to the employer itself or
  to the portal where the employer takes applications. Links on ethiotalent.com
  (for example https://ethiotalent.com/job/jobdetails/...) ARE official application
  links: keep them. If the only link in the text is a job board that just republishes
  vacancies, a Telegram link or a social page, use null for the link.
- If the employer asks people to apply in person or by post, put the full address and
  details in how_to_apply exactly as the text says.

TEXT:
""".replace("__CATEGORIES__", ", ".join(CATEGORIES)).replace("__JOB_TYPES__", ", ".join(JOB_TYPES))

SAMPLE_JOBS = [
    {
        "source_name": "sample",
        "source_url": "https://example.com/1",
        "text": "#VACANCY Senior Accountant at Test Bank S.C., Addis Ababa. Requirements: BA in "
                "Accounting, 4 years experience. Duties: prepare monthly financial reports, "
                "reconcile accounts. Deadline: 31 December 2027. Send your CV to "
                "careers@testbank.example. Join our channel @ethio_job_vacancy1 for more jobs! "
                "Found on https://palmjobs.et/jobs/123",
    },
    {  # same job in other words -> duplicate
        "source_name": "sample",
        "source_url": "https://example.com/2",
        "text": "Test Bank S.C. is hiring a Senior Accountant in Addis Ababa. Needs a BA in "
                "Accounting and 4 years of experience. Last day to apply: 31/12/2027. "
                "Email careers@testbank.example",
    },
    {  # not a job
        "source_name": "sample",
        "source_url": "https://example.com/3",
        "text": "Happy new year to all our followers! Follow our page for more news.",
    },
    {  # expired
        "source_name": "sample",
        "source_url": "https://example.com/4",
        "text": "Driver wanted at Old Transport PLC, Adama. Driving license required. "
                "Deadline: 01 January 2020. Email jobs@oldtransport.example",
    },
    {  # one announcement, two positions, apply in person -> two jobs
        "source_name": "sample",
        "source_url": "https://example.com/6",
        "text": "Test Insurance S.C. invites qualified applicants. Position 1: Claims Officer, "
                "BA in Insurance, 2 years experience, Head Office Addis Ababa. Position 2: "
                "Driver, 10+2 and 3rd grade license, 1 year experience, Adama Branch. "
                "Deadline: 15 December 2027. Apply in person with CV and non-returnable "
                "copies at Test Insurance S.C., HR Department, 3rd Floor, Bole, Addis Ababa. "
                "RELATED JOBS: Other Bank vacancy. See more on ethiojobshub.com",
    },
    {  # real apply details + ethiotalent portal link -> both must be kept
        "source_name": "sample",
        "source_url": "https://example.com/7",
        "text": "AMG Holdings is hiring a Finance Manager in Addis Ababa. BA in Accounting, 8 years "
                "experience. Deadline: 25 December 2027. How to apply: submit your CV and "
                "non-returnable copies of credentials either online at "
                "https://ethiotalent.com/job/jobdetails/12345 or in person at AMG Holdings HR "
                "Office, Bole Road, Dembel City Center, 4th Floor, Room 405, P.O. Box 1234. "
                "Email: hr@amgholdings.example",
    },
    {  # only a job-board link, no official way to apply -> rejected
        "source_name": "sample",
        "source_url": "https://example.com/5",
        "text": "Marketing Officer needed at Sample Foods PLC, Hawassa. BA in Marketing, 2 "
                "years experience. Deadline: 20 December 2027. Apply here: "
                "https://palmjobs.et/jobs/456",
    },
]


# ---------- Collect ----------
def collect_real():
    import scrapers  # scrapers.py in the same folder

    return scrapers.collect_all(url_seen)


# ---------- AI ----------
def trim_text(text):
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return text[:10000] + "\n[...]\n" + text[-(MAX_TEXT_CHARS - 10000):]


def to_job_list(data):
    """Accept {"jobs": [...]}, a list, or one object, and always return a list of dicts."""
    if isinstance(data, dict) and isinstance(data.get("jobs"), list):
        data = data["jobs"]
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict)][:MAX_JOBS_PER_POST]


def call_gemini(text):
    last_error = None
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"parts": [{"text": PROMPT + trim_text(text)}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        try:
            r = requests.post(
                url,
                headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                json=body,
                timeout=90,
            )
        except requests.RequestException as e:
            last_error = f"{model}: network error {type(e).__name__}"
            print("Gemini problem:", last_error)
            continue
        if r.status_code == 200:
            try:
                return to_job_list(
                    json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                )
            except (KeyError, IndexError, ValueError):
                last_error = f"{model}: bad answer format"
                print("Gemini problem:", last_error)
                continue
        last_error = f"{model}: HTTP {r.status_code} {r.text[:200]}"
        print("Gemini problem:", last_error)
        if r.status_code in (429, 503):
            time.sleep(10)
    print("All Gemini models failed. Last error:", last_error)
    return None


# ---------- Cleaning (Python, no AI) ----------
URL_RE = re.compile(
    r"https?://[^\s)>\]]+|www\.[^\s)>\]]+|\b(?:t\.me|telegram\.me)/[^\s)>\]]+", re.I
)
NAMES_RE = re.compile(
    "|".join(re.escape(n) for n in sorted(BLOCKED_NAMES, key=len, reverse=True)), re.I
)
EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")
_DOMAINS = "|".join(re.escape(d) for d in sorted(BLOCKED_DOMAINS, key=len, reverse=True))
BLOCKED_EMAIL_RE = re.compile(r"[\w.+-]+@(?:[\w-]+\.)*(?:" + _DOMAINS + r")\b", re.I)
BARE_DOMAIN_RE = re.compile(r"(?<![\w.-])(?:www\.)?(?:" + _DOMAINS + r")\b(?:/[^\s)>\]]*)?", re.I)


def domain_of(value):
    text = value.strip()
    if "://" not in text:
        text = "http://" + text
    host = urlparse(text).netloc.lower().split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


def is_allowed_portal(value):
    domain = domain_of(value)
    return any(domain == a or domain.endswith("." + a) for a in ALLOWED_PORTALS)


def portal_links(text):
    """Links to allowed application portals found in the original text."""
    links = []
    for match in re.finditer(r"https?://[^\s)>\]\"']+", text):
        url = match.group(0).rstrip(".,;")
        if is_allowed_portal(url) and url not in links:
            links.append(url)
    return links


# Phrases that say nothing. A how_to_apply made only of these is thrown away.
CONCRETE_WORDS = (
    "floor", "building", "street", "road", "avenue", "tower", "room", "kebele", "woreda",
    "sub-city", "subcity", "p.o", "po box", "office", "branch", "hr ", "human resource",
    "talent", "in person", "hand deliver", "bring", "submit to", "send to",
)


def is_generic_instruction(text):
    low = text.lower()
    if "@" in low or "http" in low or "www." in low or re.search(r"\d", low):
        return False
    return not any(word in low for word in CONCRETE_WORDS)


def is_blocked(value):
    if is_allowed_portal(value):
        return False
    domain = domain_of(value)
    return any(domain == b or domain.endswith("." + b) for b in BLOCKED_DOMAINS)


def clean_text(value):
    """Remove blocked links, hashtags, @mentions and job-board names from a text."""
    if not value:
        return None
    text = URL_RE.sub(lambda m: "" if is_blocked(m.group(0)) else m.group(0), str(value))
    text = BLOCKED_EMAIL_RE.sub("", text)
    text = BARE_DOMAIN_RE.sub("", text)
    text = re.sub(r"(?<!\w)#\w+", "", text)
    text = re.sub(r"(?<![\w.])@\w{3,}", "", text)
    text = NAMES_RE.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() or None


def as_text(value):
    if value is None:
        return None
    if isinstance(value, list):
        value = "\n".join(
            f"- {str(v).strip().lstrip('-• ').strip()}" for v in value if str(v).strip()
        )
    return str(value).strip() or None


def clean_link(value):
    if not value:
        return None
    url = str(value).strip().strip("<>()[]\"'")
    if url.lower().startswith("www."):
        url = "https://" + url
    if not re.match(r"https?://", url, re.I):
        return None
    return None if is_blocked(url) else url


def clean_email(value):
    if not value:
        return None
    email = str(value).strip().strip("<>()[]\"',;.").lower()
    if not EMAIL_RE.match(email):
        return None
    return None if is_blocked(email.split("@")[1]) else email


def clean_job(raw):
    if not isinstance(raw, dict):
        return None
    job = {"is_job": bool(raw.get("is_job"))}
    for key in ("title", "company", "location"):
        text = clean_text(raw.get(key))
        job[key] = text.replace("\n", " ")[:150] if text else None
    job["deadline"] = str(raw["deadline"])[:10] if raw.get("deadline") else None
    for key, limit in (
        ("summary", 300), ("full_description", 2500), ("responsibilities", 2500),
        ("requirements", 2500), ("how_to_apply", 2500),
    ):
        text = clean_text(as_text(raw.get(key)))
        job[key] = text[:limit] if text else None
    if job["how_to_apply"] and is_generic_instruction(job["how_to_apply"]):
        job["how_to_apply"] = None  # generic filler is worse than nothing
    job["category"] = raw.get("category") if raw.get("category") in CATEGORIES else "Other"
    job["job_type"] = raw.get("job_type") if raw.get("job_type") in JOB_TYPES else None
    job["official_apply_link"] = clean_link(raw.get("official_apply_link"))
    job["official_apply_email"] = clean_email(raw.get("official_apply_email"))
    return job


def validate(job):
    """Return None if the job is good, otherwise the reason it is rejected."""
    if not job or not job["is_job"]:
        return "not a job"
    if not job["title"] or not job["company"]:
        return "missing title or company"
    if not (job["summary"] or job["full_description"]):
        return "no description"
    has_instructions = bool(job["how_to_apply"] and len(job["how_to_apply"]) >= 20)
    if not (job["official_apply_link"] or job["official_apply_email"] or has_instructions):
        return "no official way to apply"
    if job["deadline"]:
        try:
            if dt.date.fromisoformat(job["deadline"]) < dt.date.today():
                return "expired"
        except ValueError:
            job["deadline"] = None
    blob = json.dumps(job, ensure_ascii=False).lower()
    if any(word in blob for word in SCAM_WORDS):
        return "scam words"
    return None


def make_hash(job):
    parts = []
    for key in ("title", "company", "location", "deadline"):
        parts.append(re.sub(r"\W+", " ", str(job.get(key) or "").lower()).strip())
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def make_slug(job, job_hash):
    base = re.sub(r"[^a-z0-9]+", "-", f"{job['title']} {job['company']}".lower())
    base = base.strip("-")[:60].strip("-")
    return f"{base or 'job'}-{job_hash[:6]}"


# ---------- Supabase ----------
def job_exists(job_hash):
    r = requests.get(
        f"{SB_URL}/rest/v1/jobs",
        headers=SB_HEADERS,
        params={"job_hash": f"eq.{job_hash}", "select": "id"},
        timeout=30,
    )
    r.raise_for_status()
    return len(r.json()) > 0


def save_job(job, job_hash, source_url, source_name):
    row = {
        "job_hash": job_hash,
        "slug": make_slug(job, job_hash),
        "title": job["title"],
        "company": job["company"],
        "location": job["location"],
        "deadline": job["deadline"],
        "summary": job["summary"],
        "full_description": job["full_description"],
        "requirements": job["requirements"],
        "responsibilities": job["responsibilities"],
        "how_to_apply": job["how_to_apply"],
        "official_apply_link": job["official_apply_link"],
        "official_apply_email": job["official_apply_email"],
        "job_type": job["job_type"],
        "category": job["category"],
        "source_name": source_name,
        "source_url": source_url,
        "is_published": AUTO_PUBLISH,
    }
    if AUTO_PUBLISH:
        row["published_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    r = requests.post(f"{SB_URL}/rest/v1/jobs", headers=SB_HEADERS, json=row, timeout=30)
    r.raise_for_status()


def mark_posted(job_id):
    r = requests.patch(
        f"{SB_URL}/rest/v1/jobs",
        headers=SB_HEADERS,
        params={"id": f"eq.{job_id}"},
        json={"posted_to_telegram": True},
        timeout=30,
    )
    r.raise_for_status()


def url_seen(url):
    """True if this link was already processed (saved, rejected or duplicate)."""
    r = requests.get(
        f"{SB_URL}/rest/v1/seen_urls",
        headers=SB_HEADERS,
        params={"url": f"eq.{url}", "select": "url"},
        timeout=30,
    )
    r.raise_for_status()
    return len(r.json()) > 0


def mark_seen(url):
    r = requests.post(
        f"{SB_URL}/rest/v1/seen_urls",
        headers={**SB_HEADERS, "Prefer": "resolution=ignore-duplicates"},
        json={"url": url},
        timeout=30,
    )
    r.raise_for_status()


# ---------- Telegram ----------
def build_caption(job, link):
    lines = [f"<b>{escape(job['title'])}</b>", f"🏢 {escape(job['company'])}"]
    if job.get("location"):
        lines.append(f"📍 {escape(job['location'])}")
    lines.append(f"⏰ Deadline: {escape(card.pretty_date(job.get('deadline')))}")
    lines.append("")
    lines.append(f'👉 <a href="{escape(link, quote=True)}">Read full details &amp; Apply on Siket Jobs</a>')
    return "\n".join(lines)


def send_telegram(text, chat_id=None):
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={
                "chat_id": chat_id or TG_CHAT,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
    except requests.RequestException as e:
        print("Telegram network error:", type(e).__name__)
        return False
    return telegram_ok(r)


def telegram_ok(r):
    if r.status_code == 429:
        wait = r.json().get("parameters", {}).get("retry_after", 10)
        time.sleep(int(wait) + 1)
        return False
    if not r.ok:
        print("Telegram error:", r.status_code, r.text[:200])
    return r.ok


def send_job(job, link, chat_id=None):
    """Branded image card + short caption with ONE link to our website."""
    caption = build_caption(job, link)
    try:
        png = card.build_card(job, SITE_URL)
    except Exception as e:  # never lose a job because of a picture problem
        print("Card failed, sending text only:", type(e).__name__, e)
        return send_telegram(caption, chat_id)
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
            data={"chat_id": chat_id or TG_CHAT, "caption": caption, "parse_mode": "HTML"},
            files={"photo": ("job.png", png, "image/png")},
            timeout=60,
        )
    except requests.RequestException as e:
        print("Telegram network error:", type(e).__name__)
        return False
    return telegram_ok(r)


def post_pending():
    """Post saved jobs that are published on the website but not yet on Telegram."""
    r = requests.get(
        f"{SB_URL}/rest/v1/jobs",
        headers=SB_HEADERS,
        params={
            "select": "id,slug,title,company,location,deadline,category",
            "posted_to_telegram": "eq.false",
            "is_published": "eq.true",
            "slug": "not.is.null",
            "order": "created_at.asc",
            "limit": str(MAX_POSTS_PER_RUN),
        },
        timeout=30,
    )
    r.raise_for_status()
    posted = 0
    for j in r.json():
        if send_job(j, f"{SITE_URL}/jobs/{j['slug']}"):
            mark_posted(j["id"])
            posted += 1
        time.sleep(3)
    return posted


# ---------- Main ----------
def process_text(text):
    """Text -> ([(clean job, reject reason), ...], ai_failed). One post can hold many jobs."""
    raw_list = call_gemini(text)
    time.sleep(4)  # be gentle with free-tier limits
    if raw_list is None:
        return [], True
    links = portal_links(text)
    results = []
    for raw in raw_list:
        job = clean_job(raw)
        if job and not job["official_apply_link"] and len(links) == 1:
            job["official_apply_link"] = links[0]
        results.append((job, validate(job)))
    return results, False


def run_test():
    print(f"TEST mode: no Supabase. Cards go to the test channel. Site link: {SITE_URL}/jobs")
    seen_hashes = set()
    for item in SAMPLE_JOBS:
        results, failed = process_text(item["text"])
        if failed:
            print("AI failed for", item["source_url"])
            continue
        if not results:
            print("Rejected (no job found):", item["source_url"])
        for job, reason in results:
            if reason:
                print(f"Rejected ({reason}):", item["source_url"], "|", job and job.get("title"))
                continue
            job_hash = make_hash(job)
            if job_hash in seen_hashes:
                print("Duplicate:", job["title"])
                continue
            seen_hashes.add(job_hash)
            job["title"] = f"{job['title']} (TEST)"
            print("OK, sending card:", job["title"], "| apply:",
                  job["official_apply_email"] or job["official_apply_link"] or "instructions")
            send_job(job, f"{SITE_URL}/jobs")
            time.sleep(3)


def run_live():
    raw_jobs = collect_real()
    print(f"Texts to process: {len(raw_jobs)}")
    stats = {"saved": 0, "duplicate": 0, "rejected": 0, "ai_failed": 0}
    for item in raw_jobs[:MAX_AI_CALLS_PER_RUN]:
        results, failed = process_text(item["text"])
        if failed:
            stats["ai_failed"] += 1
            continue  # not marked as seen, so it is tried again next run
        if not results:
            print("Rejected (no job found):", item["source_url"])
            stats["rejected"] += 1
        for job, reason in results:
            if reason:
                print(f"Rejected ({reason}):", item["source_url"], "|", job and job.get("title"))
                stats["rejected"] += 1
                continue
            job_hash = make_hash(job)
            if job_exists(job_hash):
                print("Duplicate:", job["title"])
                stats["duplicate"] += 1
            else:
                save_job(job, job_hash, item["source_url"], item.get("source_name"))
                stats["saved"] += 1
        mark_seen(item["source_url"])
    posted = post_pending()
    print("Done.", stats, "posted:", posted, "| auto-publish:", AUTO_PUBLISH)


def main():
    if MODE == "probe":
        import scrapers

        scrapers.probe()
    elif MODE == "test":
        run_test()
    else:
        run_live()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # send an alert, then fail the run so GitHub shows red
        message = f"Job bot failed: {type(e).__name__}: {str(e)[:200]}"
        print(message)
        if ADMIN_CHAT_ID:
            send_telegram(message, chat_id=ADMIN_CHAT_ID)
        sys.exit(1)
