"""Personal Telegram job alerts: who gets which job, and the text of the morning digest.

Rules (so nobody is spammed):
 - only job seekers who chose categories get alerts (no categories = no alerts)
 - a job is sent only when its category or title matches one of their categories
 - their preferred location is respected unless it is empty or "All Ethiopia"
 - ONE message per person per morning, with up to 8 jobs
"""
import datetime as dt
import re
from html import escape

MAX_JOBS_IN_DIGEST = 8

# A keyword that ends with $ must match as a whole word. Others match the start of a word
# (bank -> banking, banker). Words of 3 letters or less always match as whole words.
CATEGORY_KEYWORDS = {
    "banking and finance": [
        "bank", "finance", "financial", "account", "audit", "treasury", "credit", "loan",
        "teller", "cashier", "insurance", "economic", "economist", "business", "microfinance",
        "budget", "tax", "payroll", "investment", "actuar",
    ],
    "information technology": [
        "it", "ict", "software", "developer", "programmer", "network", "system", "database",
        "data", "cyber", "web", "mobile", "devops", "erp", "helpdesk", "technical support",
        "application", "computer", "information", "technology$",
    ],
    "engineering": [
        "engineer", "civil", "electrical", "mechanical", "construction", "surveyor",
        "architect", "technician", "maintenance", "electrician", "plumber", "mechanic",
        "foreman", "quantity",
    ],
    "healthcare": [
        "nurse", "nursing", "doctor", "physician", "pharmac", "health", "clinical", "clinic",
        "lab", "laboratory", "midwife", "medical", "surgeon", "dentist", "radiolog",
        "paramedic", "hospital",
    ],
    "education": [
        "teacher", "teaching", "lecturer", "instructor", "professor", "school", "education",
        "trainer", "tutor", "academic", "principal", "curriculum", "university", "college",
    ],
    "ngo and development": [
        "ngo", "program$", "programme$", "project", "monitoring", "evaluation", "meal$",
        "humanitarian", "protection", "livelihood", "wash$", "community", "development",
        "field", "grant", "donor", "advocacy", "resilience", "nutrition", "gender",
    ],
    "marketing and sales": [
        "marketing", "sales", "brand", "social media", "business development", "customer",
        "promotion", "retail", "merchandis", "advertis", "communication", "public relations",
        "pr$", "content", "seo$",
    ],
    "administration": [
        "admin", "secretary", "assistant", "clerk", "receptionist", "office", "hr$",
        "human resource", "logistics", "procurement", "supply", "storekeeper", "store keeper",
        "records", "registry",
    ],
}
# Other names people may use for the same group
ALIASES = {
    "finance": "banking and finance", "banking": "banking and finance", "bank": "banking and finance",
    "it": "information technology", "ict": "information technology",
    "technology": "information technology", "software": "information technology",
    "health": "healthcare", "medical": "healthcare",
    "ngo": "ngo and development", "development": "ngo and development",
    "marketing": "marketing and sales", "sales": "marketing and sales",
    "admin": "administration", "hr": "administration", "engineer": "engineering",
}
STOP_WORDS = {"and", "for", "the", "with", "other"}

ANY_LOCATION = {"", "all", "all ethiopia", "ethiopia", "anywhere", "any", "nationwide",
                "all locations", "all regions", "all cities"}
OPEN_JOB_LOCATIONS = ("ethiopia", "nationwide", "countrywide", "country wide", "various",
                      "multiple", "remote", "all regions", "any location")


def norm(text):
    text = str(text or "").lower().replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def norm_place(text):
    return norm(text).replace("abeba", "ababa")


def keyword_hit(text, keyword):
    exact = keyword.endswith("$")
    word = norm(keyword.rstrip("$"))
    pattern = r"\b" + re.escape(word) + (r"\b" if exact or len(word) <= 3 else "")
    return re.search(pattern, text) is not None


def matches_preference(job, preference):
    pref = norm(preference)
    if not pref:
        return False
    pref = ALIASES.get(pref, pref)
    category = norm(job.get("category"))
    text = f"{norm(job.get('title'))} {category}"
    if pref == "other":
        return category == "other"
    if pref == category:
        return True
    if pref in CATEGORY_KEYWORDS:
        return any(keyword_hit(text, k) for k in CATEGORY_KEYWORDS[pref])
    # free text like "Accounting" or "Auditor": match the first 6 letters of each word
    stems = [w[:6] for w in pref.split() if len(w) >= 4 and w not in STOP_WORDS]
    return any(re.search(r"\b" + re.escape(s), text) for s in stems)


def matches_category(job, preferences):
    return any(matches_preference(job, p) for p in preferences or [])


def matches_location(job, preference):
    prefs = [preference] if isinstance(preference, str) else list(preference or [])
    prefs = [norm_place(p) for p in prefs if norm_place(p)]
    if not prefs or any(p in ANY_LOCATION for p in prefs):
        return True
    place = norm_place(job.get("location"))
    if not place:
        return True  # the job did not say where: do not hide it
    if place in ANY_LOCATION or any(place.startswith(o) for o in OPEN_JOB_LOCATIONS):
        return True
    return any(p in place or place in p for p in prefs)


# ---------- subscribers (read from the Supabase Auth user) ----------
def get_meta(user, key):
    """app_metadata first (only our server can write it), then user_metadata."""
    for bucket in ("app_metadata", "user_metadata"):
        value = (user.get(bucket) or {}).get(key)
        if value not in (None, "", []):
            return value
    return None


def subscriber_from_user(user):
    """Return (subscriber or None, reason it was skipped)."""
    if get_meta(user, "account_type") != "job_seeker":
        return None, "not a job seeker"
    chat_id = get_meta(user, "telegram_chat_id")
    if not chat_id:
        return None, "no telegram id"
    chat_id = str(chat_id).strip()
    if not re.fullmatch(r"-?\d{5,15}", chat_id):
        return None, "telegram id is not a number (a bot cannot message a @username)"
    if get_meta(user, "telegram_alerts_enabled") is False:
        return None, "alerts turned off"
    categories = get_meta(user, "preferred_categories") or []
    if isinstance(categories, str):
        categories = [c.strip() for c in re.split(r"[,;]", categories) if c.strip()]
    categories = [str(c) for c in categories if str(c).strip()]
    if not categories:
        return None, "no categories chosen"
    return {
        "id": str(user.get("id", "")),
        "chat_id": chat_id,
        "categories": categories,
        "location": get_meta(user, "preferred_location") or "",
    }, None


# ---------- the morning message ----------
def pretty_date(value):
    try:
        return dt.date.fromisoformat(str(value)[:10]).strftime("%d %b %Y").lstrip("0")
    except (ValueError, TypeError):
        return "Not stated"


def short(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def build_digest(jobs, site_url, instant=False):
    shown = jobs[:MAX_JOBS_IN_DIGEST]
    count = len(jobs)
    plural = "s" if count != 1 else ""
    heading = (f"🔔 <b>{count} new job{plural} for you on Siket Jobs</b>" if instant
               else f"☀️ <b>Good morning! {count} new job{plural} for you on Siket Jobs</b>")
    lines = [heading, ""]
    for job in shown:
        link = f"{site_url}/jobs/{job['slug']}"
        lines.append(f'• <a href="{escape(link, quote=True)}">{escape(short(job["title"], 90))}</a>')
        where = f" · 📍 {escape(short(job['location'], 40))}" if job.get("location") else ""
        lines.append(f"   🏢 {escape(short(job['company'], 60))}{where}")
        lines.append(f"   ⏰ Deadline: {escape(pretty_date(job.get('deadline')))}")
        lines.append("")
    if count > len(shown):
        lines.append(f'+ {count - len(shown)} more: <a href="{escape(site_url, quote=True)}/jobs">see all jobs</a>')
        lines.append("")
    lines.append(
        f'You get this because you chose Telegram alerts. '
        f'<a href="{escape(site_url, quote=True)}/dashboard">Change your categories</a> any time.'
    )
    return "\n".join(lines)
