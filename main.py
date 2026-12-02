"""BEU job bot - version 1.

Flow: collect job text -> Gemini extracts JSON -> Python checks it ->
Supabase saves it (and stops duplicates) -> Telegram posts it.

MODE=test  uses 4 sample texts (no websites needed) to prove everything works.
MODE=live  uses collect_real(), where we will add the first website.
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time

import requests

# ---------- Settings (all secrets come from GitHub Secrets) ----------
TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT = os.environ["TELEGRAM_CHANNEL_ID"]
SB_URL = os.environ["SUPABASE_URL"].rstrip("/")
SB_KEY = os.environ["SUPABASE_KEY"]
GEMINI_KEY = os.environ["GEMINI_API_KEY"]
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "")  # optional: your own chat for error alerts
MODE = os.environ.get("MODE", "test")

# Tried in this order. Change with the GEMINI_MODELS variable if Google renames models.
MODELS = [
    m.strip()
    for m in os.environ.get(
        "GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash"
    ).split(",")
    if m.strip()
]

MAX_POSTS_PER_RUN = 10
MAX_AI_CALLS_PER_RUN = 15  # protects the free AI limit; the rest waits for the next run
SCAM_WORDS = [
    "registration fee", "processing fee", "pay a fee", "send money",
    "deposit required", "pay to apply",
]

SB_HEADERS = {"apikey": SB_KEY, "Content-Type": "application/json"}

PROMPT = """You extract job vacancy data from text.
Return ONLY one JSON object with these keys:
title, company, location, deadline (format YYYY-MM-DD, or null),
qualifications (short text, or null), apply_link (a URL, or null),
is_job (true or false).
Rules: never invent data, use null when something is missing, keep names in
their original language, and set is_job to false if the text is not a real
job vacancy.

TEXT:
"""

SAMPLE_JOBS = [
    {
        "source_url": "https://example.com/job/1",
        "text": "VACANCY: Accountant. Test Company PLC is looking for an Accountant in "
                "Addis Ababa. Requirements: BA degree in Accounting, 2 years experience. "
                "Deadline: 31 December 2027. Apply at https://example.com/apply/accountant",
    },
    {  # same job, different words -> should be skipped as duplicate
        "source_url": "https://example.com/job/2",
        "text": "Job opening - Accountant (Test Company PLC), Addis Ababa. Needs a BA in "
                "Accounting and 2 years of experience. Last day to apply: 31/12/2027. "
                "Apply: https://example.com/apply/accountant",
    },
    {  # not a job -> should be rejected
        "source_url": "https://example.com/news/3",
        "text": "Happy new year to all our followers! Follow our page for more news.",
    },
    {  # expired -> should be rejected
        "source_url": "https://example.com/job/4",
        "text": "Driver wanted at Old Transport PLC, Adama. Driving license required. "
                "Deadline: 01 January 2020. Apply at https://example.com/apply/driver",
    },
]


# ---------- Collect ----------
def collect_real():
    import scrapers  # scrapers.py in the same folder

    return scrapers.collect_all(url_seen)


# ---------- AI ----------
def call_gemini(text):
    last_error = None
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"parts": [{"text": PROMPT + text[:6000]}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        try:
            r = requests.post(
                url,
                headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                json=body,
                timeout=60,
            )
        except requests.RequestException as e:
            last_error = f"{model}: network error {type(e).__name__}"
            print("Gemini problem:", last_error)
            continue
        if r.status_code == 200:
            try:
                data = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                if isinstance(data, list):
                    data = data[0] if data else None
                return data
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


# ---------- Python checks (no AI needed) ----------
def validate(job):
    if not isinstance(job, dict) or not job.get("is_job"):
        return "not a job"
    if not job.get("title") or not job.get("company"):
        return "missing title or company"
    deadline = job.get("deadline")
    if deadline:
        try:
            if dt.date.fromisoformat(str(deadline)) < dt.date.today():
                return "expired"
        except ValueError:
            job["deadline"] = None
    blob = json.dumps(job, ensure_ascii=False).lower()
    if any(word in blob for word in SCAM_WORDS):
        return "scam words"
    return None


def make_hash(job):
    parts = []
    for key in ("title", "company", "deadline"):
        value = re.sub(r"\W+", " ", str(job.get(key) or "").lower()).strip()
        parts.append(value)
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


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


def save_job(job, job_hash, source_url):
    row = {
        "job_hash": job_hash,
        "title": job.get("title"),
        "company": job.get("company"),
        "location": job.get("location"),
        "deadline": job.get("deadline"),
        "apply_link": job.get("apply_link"),
        "source_url": source_url,
        "description": job.get("qualifications"),
    }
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
    if MODE == "test":
        return False
    r = requests.get(
        f"{SB_URL}/rest/v1/seen_urls",
        headers=SB_HEADERS,
        params={"url": f"eq.{url}", "select": "url"},
        timeout=30,
    )
    r.raise_for_status()
    return len(r.json()) > 0


def mark_seen(url):
    if MODE == "test":
        return
    r = requests.post(
        f"{SB_URL}/rest/v1/seen_urls",
        headers={**SB_HEADERS, "Prefer": "resolution=ignore-duplicates"},
        json={"url": url},
        timeout=30,
    )
    r.raise_for_status()


# ---------- Telegram ----------
def esc(value):
    return html.escape(str(value))


def format_post(j):
    lines = [f"<b>{esc(j['title'])}</b>", f"🏢 {esc(j['company'])}"]
    if j.get("location"):
        lines.append(f"📍 {esc(j['location'])}")
    if j.get("deadline"):
        lines.append(f"⏰ Deadline: {esc(j['deadline'])}")
    if j.get("description"):
        lines.append(f"📋 {esc(str(j['description'])[:600])}")
    link = j.get("apply_link") or j.get("source_url")
    if link and str(link).startswith("http"):
        lines.append(f'🔗 <a href="{html.escape(link, quote=True)}">Apply / details</a>')
    return "\n\n".join(lines)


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
    if r.status_code == 429:
        wait = r.json().get("parameters", {}).get("retry_after", 10)
        time.sleep(int(wait) + 1)
        return False
    if not r.ok:
        print("Telegram error:", r.status_code, r.text[:200])
    return r.ok


def post_pending():
    """Post every saved job that was not posted yet (also retries old failures)."""
    r = requests.get(
        f"{SB_URL}/rest/v1/jobs",
        headers=SB_HEADERS,
        params={
            "posted_to_telegram": "eq.false",
            "order": "created_at.asc",
            "limit": str(MAX_POSTS_PER_RUN),
        },
        timeout=30,
    )
    r.raise_for_status()
    posted = 0
    for j in r.json():
        if send_telegram(format_post(j)):
            mark_posted(j["id"])
            posted += 1
        time.sleep(3)
    return posted


# ---------- Main ----------
def main():
    if MODE == "probe":  # only look at the sources, no AI, no saving, no posting
        import scrapers

        scrapers.probe()
        return

    raw_jobs = SAMPLE_JOBS if MODE == "test" else collect_real()
    print(f"Mode: {MODE}. Texts to process: {len(raw_jobs)}")
    stats = {"saved": 0, "duplicate": 0, "rejected": 0, "ai_failed": 0}

    for item in raw_jobs[:MAX_AI_CALLS_PER_RUN]:
        job = call_gemini(item["text"])
        time.sleep(4)  # be gentle with free-tier limits
        if job is None:
            stats["ai_failed"] += 1
            continue  # not marked as seen, so it is tried again next run
        reason = validate(job)
        if reason:
            print(f"Rejected ({reason}):", str(job.get("title")))
            stats["rejected"] += 1
        else:
            job_hash = make_hash(job)
            if job_exists(job_hash):
                print("Duplicate:", job.get("title"))
                stats["duplicate"] += 1
            else:
                save_job(job, job_hash, item["source_url"])
                stats["saved"] += 1
        mark_seen(item["source_url"])

    posted = post_pending()
    print("Done.", stats, "posted:", posted)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # send an alert, then fail the run so GitHub shows red
        message = f"Job bot failed: {type(e).__name__}: {str(e)[:200]}"
        print(message)
        if ADMIN_CHAT_ID:
            send_telegram(message, chat_id=ADMIN_CHAT_ID)
        sys.exit(1)
