"""Siket Jobs morning alerts (about 09:00 Ethiopia time).

Sends each subscriber ONE personal Telegram message with the new published jobs that match
the categories (and location) they chose. Runs as its own workflow, so it never touches the
job-posting bot.

Needs (GitHub Secrets): TELEGRAM_BOT_TOKEN, SUPABASE_URL, SUPABASE_KEY (the sb_secret key).
Optional: SITE_URL, ADMIN_CHAT_ID, DIGEST_ONLY_CHAT_ID, DM_MAX_AGE_DAYS,
ALERT_STYLE=instant (sent right after a live run: no report to the admin) or morning (default).
DRY_RUN=true only prints who would get what and sends nothing.
TEST_TO_ADMIN=true sends one example to ADMIN_CHAT_ID and to nobody else.
"""
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

import requests

import alerts

TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
SB_URL = os.environ["SUPABASE_URL"].rstrip("/")
SB_KEY = os.environ["SUPABASE_KEY"]
SITE_URL = (os.environ.get("SITE_URL") or "https://siketjobs.et").rstrip("/")
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
DIGEST_ONLY_CHAT_ID = os.environ.get("DIGEST_ONLY_CHAT_ID", "").strip()  # test: send to ONE chat
DM_MAX_AGE_DAYS = int(os.environ.get("DM_MAX_AGE_DAYS", "2") or 2)
BANNER = Path(__file__).parent / "assets" / "alert-banner.png"
TEST_TO_ADMIN = os.environ.get("TEST_TO_ADMIN", "false").strip().lower() == "true"
DRY_RUN = os.environ.get("DRY_RUN", "false").strip().lower() == "true"
INSTANT = os.environ.get("ALERT_STYLE", "morning").strip().lower() == "instant"

SB_HEADERS = {"apikey": SB_KEY, "Content-Type": "application/json"}


def is_expired(job):
    try:
        return bool(job.get("deadline")) and dt.date.fromisoformat(str(job["deadline"])[:10]) < dt.date.today()
    except ValueError:
        return False


def send_admin(text):
    if not ADMIN_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": ADMIN_CHAT_ID, "text": text},
            timeout=30,
        )
    except requests.RequestException:
        pass


def fetch_subscribers():
    """Job seekers who connected Telegram. The secret key goes in the apikey header only."""
    users, page = [], 1
    while page <= 50:
        r = requests.get(
            f"{SB_URL}/auth/v1/admin/users",
            headers={"apikey": SB_KEY},
            params={"page": page, "per_page": 200},
            timeout=30,
        )
        r.raise_for_status()
        batch = r.json().get("users", [])
        users += batch
        if len(batch) < 200:
            break
        page += 1
    subscribers, skipped, fields = [], {}, {}
    for user in users:
        sub, reason = alerts.subscriber_from_user(user)
        if sub:
            subscribers.append(sub)
        else:
            skipped[reason] = skipped.get(reason, 0) + 1
        for bucket in ("app_metadata", "user_metadata"):  # field NAMES only, never the values
            for key in user.get(bucket) or {}:
                fields[f"{bucket}.{key}"] = fields.get(f"{bucket}.{key}", 0) + 1
    print(f"Users: {len(users)} | subscribers: {len(subscribers)} | skipped: {skipped or 'none'}")
    print("Fields found on users (name: how many users):", dict(sorted(fields.items())))
    return subscribers


def fetch_digest_jobs(only_new=True):
    """Published jobs not yet in a digest. Returns (fresh jobs, ids to mark without sending)."""
    r = requests.get(
        f"{SB_URL}/rest/v1/jobs",
        headers=SB_HEADERS,
        params={
            "select": "id,slug,title,company,location,deadline,category,published_at",
            "is_published": "eq.true",
            **({"dm_alerts_sent": "eq.false"} if only_new else {}),
            "slug": "not.is.null",
            "order": "published_at.desc",
            "limit": "300",
        },
        timeout=30,
    )
    r.raise_for_status()
    fresh, stale = [], []
    for job in r.json():
        too_old = False
        try:
            when = dt.datetime.fromisoformat(str(job.get("published_at")).replace("Z", "+00:00"))
            too_old = (dt.datetime.now(dt.timezone.utc) - when).days >= DM_MAX_AGE_DAYS
        except ValueError:
            pass
        (stale if (is_expired(job) or too_old) else fresh).append(job)
    return fresh, [j["id"] for j in stale]


def mark_dm_sent(job_ids):
    for i in range(0, len(job_ids), 100):
        chunk = job_ids[i:i + 100]
        r = requests.patch(
            f"{SB_URL}/rest/v1/jobs",
            headers=SB_HEADERS,
            params={"id": f"in.({','.join(str(x) for x in chunk)})"},
            json={"dm_alerts_sent": True},
            timeout=30,
        )
        r.raise_for_status()


def call_telegram(method, payload, photo=None):
    """One Telegram call, tried again once when Telegram asks to wait. None = no connection."""
    r = None
    for _ in range(2):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/{method}",
                data=payload,
                files={"photo": ("banner.png", photo, "image/png")} if photo else None,
                timeout=30,
            )
        except requests.RequestException as e:
            print("Telegram network error:", type(e).__name__)
            return None
        if r.status_code != 429:
            break
        time.sleep(int(r.json().get("parameters", {}).get("retry_after", 10)) + 1)
    return r


banner_id = None  # Telegram's own copy of the banner, so it is uploaded only once


def send_dm(chat_id, text):
    """The banner with the text and buttons under it. Returns ok / blocked / no_chat / error."""
    global banner_id
    base = {"chat_id": chat_id, "parse_mode": "HTML",
            "reply_markup": json.dumps(alerts.build_buttons(SITE_URL))}
    message = {**base, "caption": text}
    if banner_id:
        r = call_telegram("sendPhoto", {**message, "photo": banner_id})
    else:
        r = call_telegram("sendPhoto", message, photo=BANNER.read_bytes())
    if r is not None and r.status_code == 400 and "chat not found" not in r.text.lower():
        print("Banner refused, sending text only:", r.text[:120])
        r = call_telegram("sendMessage", {**base, "text": text, "disable_web_page_preview": "true"})
    if r is None:
        return "error"
    if r.ok:
        photos = r.json().get("result", {}).get("photo")
        if photos:
            banner_id = photos[-1]["file_id"]
        return "ok"
    if r.status_code == 403:
        return "blocked"  # the person blocked the bot
    if r.status_code == 400 and "chat not found" in r.text.lower():
        return "no_chat"  # the person never pressed Start on the bot
    print("Telegram DM error:", r.status_code, r.text[:120])
    return "error"


def send_test():
    """The newest jobs to ADMIN_CHAT_ID and nobody else. Marks nothing as sent."""
    if not ADMIN_CHAT_ID:
        print("Add the secret ADMIN_CHAT_ID first.")
        sys.exit(1)
    jobs, _ = fetch_digest_jobs(only_new=False)
    if not jobs:
        print("No published jobs from the last days to show.")
        return
    name = next((s["name"] for s in fetch_subscribers() if s["chat_id"] == ADMIN_CHAT_ID), "")
    result = send_dm(ADMIN_CHAT_ID, alerts.build_digest(jobs, SITE_URL, name))
    print("Test message to the admin only:", result)
    if result != "ok":
        sys.exit(1)


def main():
    if TEST_TO_ADMIN:
        send_test()
        return
    print("DRY RUN: nothing will be sent." if DRY_RUN else
          f"Sending personal alerts ({'instant' if INSTANT else 'morning'}).")
    fresh, stale_ids = fetch_digest_jobs()
    print(f"Jobs for this digest: {len(fresh)} (skipped as old or expired: {len(stale_ids)})")
    if not fresh:  # nothing new: do not even load the users
        if stale_ids and not DRY_RUN and not DIGEST_ONLY_CHAT_ID:
            mark_dm_sent(stale_ids)
        print("No new jobs to send.")
        return
    subscribers = fetch_subscribers()
    if DIGEST_ONLY_CHAT_ID:
        subscribers = [s for s in subscribers if s["chat_id"] == DIGEST_ONLY_CHAT_ID]
        print(f"TEST: only the chat set in DIGEST_ONLY_CHAT_ID ({len(subscribers)} found). "
              "Jobs will NOT be marked as sent.")

    counts = {"ok": 0, "blocked": 0, "no_chat": 0, "error": 0, "no_match": 0}
    attempts = 0
    for sub in subscribers:
        matched = [j for j in fresh
                   if alerts.matches_category(j, sub["categories"])
                   and alerts.matches_location(j, sub["location"])]
        if not matched:
            counts["no_match"] += 1
            continue
        if DRY_RUN:
            print(f"[dry run] subscriber {sub['id'][:8]} would get {len(matched)} job(s):",
                  "; ".join(j["title"] for j in matched[:5]))
            continue
        attempts += 1
        counts[send_dm(sub["chat_id"], alerts.build_digest(matched, SITE_URL, sub["name"]))] += 1
        time.sleep(0.1)  # far below Telegram's limit of about 30 messages per second

    print("Digest done.", counts, "(dry run)" if DRY_RUN else "")
    if DRY_RUN or DIGEST_ONLY_CHAT_ID:
        return
    if attempts and counts["ok"] == 0 and counts["error"] == attempts:
        print("No message could be sent, so the jobs are NOT marked and will be tried again.")
        send_admin("Morning digest failed: no DM could be sent. Check the bot token.")
        return
    mark_dm_sent([j["id"] for j in fresh] + stale_ids)
    if not INSTANT and (counts["blocked"] or counts["no_chat"] or counts["error"]):
        send_admin(  # the daily run reports problems; instant runs stay quiet
            f"Morning digest: sent {counts['ok']}, blocked the bot {counts['blocked']}, "
            f"never pressed Start {counts['no_chat']}, errors {counts['error']}."
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        message = f"Morning digest failed: {type(e).__name__}: {str(e)[:200]}"
        print(message)
        send_admin(message)
        sys.exit(1)
