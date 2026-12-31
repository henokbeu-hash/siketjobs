"""Personal Telegram job alerts: who gets which job, and the text of the message.

Rules (so nobody is spammed):
 - only job seekers who chose categories get alerts (no categories = no alerts)
 - a job is sent only when its category or title matches one of their categories
 - their preferred location is respected unless it is empty or "All Ethiopia"
 - ONE message per person per morning, with up to 8 jobs
"""
import datetime as dt
import re
from html import escape, unescape

MAX_JOBS_IN_DIGEST = 8
MAX_CAPTION = 1024  # Telegram allows no more text under a picture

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


def first_name(user):
    """The first name, or "" when the person gave none (never a part of the email address)."""
    words = str(get_meta(user, "full_name") or "").split()
    return short(words[0], 30) if words and "@" not in words[0] else ""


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
        "name": first_name(user),
        "categories": categories,
        "location": get_meta(user, "preferred_location") or "",
    }, None


# ---------- the message ----------
ETHIOPIA = dt.timezone(dt.timedelta(hours=3))


def greeting(now, name=""):
    """Good morning / afternoon / evening by the clock in Ethiopia, with the person's name."""
    hour = now.astimezone(ETHIOPIA).hour
    if 5 <= hour < 12:
        words = "Good morning"
    elif 12 <= hour < 17:
        words = "Good afternoon"
    elif 17 <= hour < 22:
        words = "Good evening"
    else:
        words = "Hello"
    return f"{words}, {name}" if name else words


def closing_text(value, now):
    try:
        day = dt.date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return "No closing date given"
    left = (day - now.astimezone(ETHIOPIA).date()).days
    if left == 0:
        return "Closes today"
    if left == 1:
        return "Closes tomorrow"
    if 1 < left <= 7:
        return f"Closes in {left} days"
    return "Closes " + day.strftime("%d %b %Y").lstrip("0")


def short(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def visible_length(html):
    """How Telegram counts: without the tags and links, and most emoji count as two."""
    return len(unescape(re.sub(r"<[^>]+>", "", html)).encode("utf-16-le")) // 2


def build_digest(jobs, site_url, name="", now=None):
    """The text under the banner: as many jobs as fit, at most MAX_JOBS_IN_DIGEST."""
    now = now or dt.datetime.now(dt.timezone.utc)
    count = len(jobs)
    top = (f"👋 <b>{escape(greeting(now, name))}</b>\n"
           f"<b>{count} new job{'s' if count != 1 else ''}</b> in the fields you chose:")
    parts = []
    for number, job in enumerate(jobs[:MAX_JOBS_IN_DIGEST], 1):
        link = escape(f"{site_url}/jobs/{job['slug']}", quote=True)
        where = " · ".join(filter(None, [
            escape(short(job.get("company"), 50)), escape(short(job.get("location"), 30))]))
        lines = [f'<b>{number}. <a href="{link}">{escape(short(job["title"], 80))}</a></b>']
        if where:
            lines.append(f"🏢 {where}")
        lines.append(f"⏰ {closing_text(job.get('deadline'), now)}")
        parts.append("\n".join(lines))

    def join(shown):
        more = count - shown
        end = [f"<i>And {more} more on Siket Jobs.</i>"] if more else []
        return "\n\n".join([top, *parts[:shown], *end])

    shown = len(parts)
    while shown > 1 and visible_length(join(shown)) > MAX_CAPTION:
        shown -= 1
    return join(shown)


def build_buttons(site_url):
    return {"inline_keyboard": [
        [{"text": "🔎 See all jobs", "url": f"{site_url}/jobs"}],
        [{"text": "⚙️ Change or stop alerts", "url": f"{site_url}/dashboard#profile"}],
    ]}
