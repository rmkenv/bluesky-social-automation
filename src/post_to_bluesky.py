"""Post new RSS entries to Bluesky with link cards and generated hashtags.

Environment variables
---------------------
BLUESKY_HANDLE        Bluesky handle, e.g. you.bsky.social (required unless DRY_RUN)
BLUESKY_PASSWORD      Bluesky *app password* (required unless DRY_RUN)
GEMINI_API_KEY        Optional. Enables Gemini hashtag generation.
GEMINI_MODEL          Optional. Defaults to "gemini-flash-latest".
OLLAMA_API_KEY        Optional. Enables Ollama Cloud hashtag generation.
OLLAMA_MODEL          Optional. Defaults to "gpt-oss:20b".
GUARDIAN_API_KEY      Optional. Reads The Guardian through its official API instead of RSS.
LLM_PROVIDER          Optional. "gemini" (default) or "ollama": which to try first.
MAX_POSTS_PER_RUN     Optional. Defaults to 2.
POST_WINDOW_MINUTES   Optional. Spread posts at random times over this many minutes.
                      Defaults to 0 (post right away). The hourly workflow sets 45.
MAX_ENTRY_AGE_DAYS    Optional. Skip feed entries older than this. Defaults to 3.
RETENTION_DAYS        Optional. Prune tracking records older than this. Defaults to 120.
NEWSLETTER_FEED_URL   Optional. Delta T issues feed. Defaults to the Buttondown RSS feed.
NEWSLETTER_URL        Optional. Subscribe page linked from issue posts.
DRY_RUN               Optional. "1" = fetch and build posts, but don't log in or post.
"""

import calendar
import hashlib
import json
import os
import random
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import feedparser
import requests

CLIMATE_HASHTAGS = ["ClimateAction", "ClimateChange", "ClimateCrisis", "Sustainability", "ClimateJustice"]
ENERGY_HASHTAGS = ["EnergyTransition", "CleanEnergy", "EnergyPolicy", "PowerGrid", "Electricity"]
ENERGY_MANAGEMENT_HASHTAGS = ["EnergyManagement", "EnergyEfficiency", "Facilities", "Buildings", "HVAC"]
NEWSLETTER_HASHTAGS = ["EnergyManagement", "EnergyManagers", "DeltaT"]

# Keeps only the energy stories from feeds that also cover other subjects.
ENERGY_FILTER = re.compile(
    r"\b(energy|electricity|electrification|hvac|heat pumps?|boilers?|chillers?|refrigerants?|"
    r"microgrids?|solar|geothermal|battery storage|(?:power|gas) plants?|utility (?:bills?|costs?|rates?)|"
    r"demand response|building performance standards?|decarboni[sz]\w*|net[- ]zero|emissions?)\b",
    re.IGNORECASE,
)

# url: the feed. guardian_tag: read this tag from the Guardian API when GUARDIAN_API_KEY
# is set, because the Guardian blocks RSS requests from GitHub. topic: posts alternate between topics. hashtags: used to fill up to three tags. filter: optional; an entry's
# title or summary must match it.
FEEDS = [
    # Climate
    {"url": "https://www.theguardian.com/environment/climate-crisis/rss",
     "guardian_tag": "environment/climate-crisis", "topic": "climate", "hashtags": CLIMATE_HASHTAGS},
    {"url": "https://yaleclimateconnections.org/feed/", "topic": "climate", "hashtags": CLIMATE_HASHTAGS},
    {"url": "https://www.nature.com/nclimate.rss", "topic": "climate", "hashtags": CLIMATE_HASHTAGS},
    # Energy
    {"url": "https://www.utilitydive.com/feeds/news/", "topic": "energy", "hashtags": ENERGY_HASHTAGS},
    {"url": "https://www.canarymedia.com/rss.rss", "topic": "energy", "hashtags": ENERGY_HASHTAGS},
    {"url": "https://www.eia.gov/rss/todayinenergy.xml", "topic": "energy", "hashtags": ENERGY_HASHTAGS},
    # Energy management: the institutional sources Delta T reads (campuses, schools,
    # cities, hospitals), energy stories only
    {"url": "https://www.facilitiesdive.com/feeds/news/",
     "topic": "energy_management", "hashtags": ENERGY_MANAGEMENT_HASHTAGS, "filter": ENERGY_FILTER},
    {"url": "https://www.highereddive.com/feeds/news/",
     "topic": "energy_management", "hashtags": ENERGY_MANAGEMENT_HASHTAGS, "filter": ENERGY_FILTER},
    {"url": "https://www.k12dive.com/feeds/news/",
     "topic": "energy_management", "hashtags": ENERGY_MANAGEMENT_HASHTAGS, "filter": ENERGY_FILTER},
    {"url": "https://www.smartcitiesdive.com/feeds/news/",
     "topic": "energy_management", "hashtags": ENERGY_MANAGEMENT_HASHTAGS, "filter": ENERGY_FILTER},
]

# Each new Delta T issue gets its own post, ahead of the news rotation and outside its cap.
NEWSLETTER = {
    "name": "Delta T",
    "url": os.environ.get("NEWSLETTER_FEED_URL") or "https://buttondown.com/deltaT/rss",
    "subscribe_url": os.environ.get("NEWSLETTER_URL") or "https://buttondown.com/deltaT",
    "blurb": "What changed in energy for campuses, school districts, cities and hospitals.",
    "topic": "newsletter",
    "hashtags": NEWSLETTER_HASHTAGS,
}

POSTED_FILE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "posted_entries.json"))
USER_AGENT = "Mozilla/5.0 (compatible; bluesky-social-automation/2.0; +https://github.com/rmkenv/bluesky-social-automation)"
HTTP_TIMEOUT = 20

GUARDIAN_API_URL = "https://content.guardianapis.com/search"
OLLAMA_CHAT_URL = "https://ollama.com/api/chat"
OLLAMA_TIMEOUT = 60

MAX_GRAPHEMES = 300          # Bluesky post limit
MAX_TAG_LEN = 64             # Bluesky tag facet limit
MAX_THUMB_BYTES = 950_000    # Bluesky blob limit for external thumbs is ~976 KB

# Whole words that must never be a hashtag or a word inside one.
BANNED_WORDS = {
    "article", "news", "report", "story", "update", "read", "more", "about", "from",
    "with", "this", "that", "these", "those", "there", "their", "they", "them",
    "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
    "have", "has", "had", "having", "been", "being", "some", "same", "such",
    "time", "year", "people", "world", "make", "just", "know", "take", "into",
    "your", "could", "would", "should", "than", "then", "now", "look",
    "only", "come", "over", "think", "also", "back", "after", "use", "two",
    "first", "last", "long", "great", "little", "very", "much", "good", "new",
}

# Fallback keyword -> hashtag map. Multi-word phrases are checked first.
PHRASE_TAGS = {
    "net zero": "NetZero",
    "sea level": "SeaLevelRise",
    "fossil fuel": "FossilFuels",
    "renewable energy": "RenewableEnergy",
    "extreme weather": "ExtremeWeather",
    "heatwave": "Heatwave",
    "heat wave": "Heatwave",
    "carbon capture": "CarbonCapture",
    "electric vehicle": "ElectricVehicles",
    "climate policy": "ClimatePolicy",
    "climate finance": "ClimateFinance",
    "air pollution": "AirPollution",
    "clean energy": "CleanEnergy",
    "energy management": "EnergyManagement",
    "energy efficiency": "EnergyEfficiency",
    "energy efficient": "EnergyEfficiency",
    "energy code": "EnergyCodes",
    "building performance standard": "BuildingPerformance",
    "demand response": "DemandResponse",
    "heat pump": "HeatPumps",
    "data center": "DataCenters",
    "battery storage": "EnergyStorage",
    "energy storage": "EnergyStorage",
    "smart building": "SmartBuildings",
    "offshore wind": "OffshoreWind",
}
WORD_TAGS = {
    "carbon": "Carbon", "emissions": "Emissions", "emission": "Emissions",
    "renewable": "RenewableEnergy", "renewables": "RenewableEnergy",
    "solar": "SolarEnergy", "wind": "WindEnergy", "methane": "Methane",
    "biodiversity": "Biodiversity", "conservation": "Conservation",
    "pollution": "Pollution", "greenhouse": "GreenhouseGases",
    "ocean": "Oceans", "oceans": "Oceans", "glacier": "Glaciers", "glaciers": "Glaciers",
    "arctic": "Arctic", "antarctic": "Antarctica", "antarctica": "Antarctica",
    "drought": "Drought", "flood": "Flooding", "floods": "Flooding", "flooding": "Flooding",
    "wildfire": "Wildfires", "wildfires": "Wildfires", "hurricane": "Hurricanes",
    "hurricanes": "Hurricanes", "storm": "Storms", "storms": "Storms",
    "ipcc": "IPCC", "cop": "COP", "adaptation": "ClimateAdaptation",
    "mitigation": "ClimateMitigation", "resilience": "ClimateResilience",
    "deforestation": "Deforestation", "forest": "Forests", "forests": "Forests",
    "coal": "Coal", "oil": "OilAndGas", "gas": "OilAndGas", "energy": "Energy",
    "agriculture": "Agriculture", "farming": "Agriculture", "water": "Water",
    "nuclear": "NuclearEnergy", "geothermal": "Geothermal", "hydrogen": "Hydrogen",
    "microgrid": "Microgrids", "microgrids": "Microgrids", "grid": "PowerGrid",
    "transmission": "Transmission", "electricity": "Electricity", "electrification": "Electrification",
    "hvac": "HVAC", "refrigerant": "Refrigerants", "refrigerants": "Refrigerants",
    "heat": "ExtremeHeat", "wildlife": "Wildlife", "coral": "CoralReefs",
}


# --- Tracking file -----------------------------------------------------------

def load_posted_entries(path=POSTED_FILE):
    if not os.path.exists(path):
        print("posted_entries.json not found, starting fresh.")
        return {}
    with open(path, "r", encoding="utf-8") as f:
        # Let a corrupt file raise: silently starting fresh would re-post everything.
        return json.load(f)


def save_posted_entries(posted_entries, path=POSTED_FILE):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(posted_entries, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def prune_posted_entries(posted_entries, retention_days, keep_keys=()):
    """Drop records older than retention_days, except any still listed in a current feed
    (keep_keys), so an undated item can never be re-posted after its record is pruned."""
    keep_keys = set(keep_keys)
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    kept = {}
    for key, rec in posted_entries.items():
        if key in keep_keys:
            kept[key] = rec
            continue
        try:
            posted = datetime.fromisoformat(rec.get("date_posted", ""))
        except ValueError:
            kept[key] = rec
            continue
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        if posted >= cutoff:
            kept[key] = rec
    return kept


def entry_key(link):
    return hashlib.md5(link.encode("utf-8")).hexdigest()


# --- Hashtags ----------------------------------------------------------------

def strip_html(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def split_camel(tag):
    return [w.lower() for w in re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+", tag)]


def sanitize_tag(raw):
    """Turn model output like '#climate action' or '"NetZero"' into a valid tag, or None."""
    words = re.findall(r"[A-Za-z0-9]+", raw or "")
    if not words:
        return None
    tag = "".join(w if (w.isupper() and len(w) > 1) else w[:1].upper() + w[1:] for w in words)
    if tag.isdigit() or len(tag) > MAX_TAG_LEN:
        return None
    # Compare whole words, not substrings: substring matching used to reject
    # RenewableEnergy ("new"), GreenhouseGases ("use") and Snowfall ("now").
    if any(w in BANNED_WORDS for w in split_camel(tag)) or tag.lower() in BANNED_WORDS:
        return None
    return tag


def finalize_tags(tags, count=3, defaults=CLIMATE_HASHTAGS):
    out, seen = [], set()
    for t in list(tags) + list(defaults):
        t = sanitize_tag(t)
        if t and t.lower() not in seen:
            out.append(t)
            seen.add(t.lower())
        if len(out) == count:
            break
    return out


def basic_hashtags(title, description, defaults=CLIMATE_HASHTAGS):
    text = f" {strip_html(title)} {strip_html(description)} ".lower()
    found = []
    for phrase, tag in PHRASE_TAGS.items():
        if f" {phrase}" in text:
            found.append(tag)
    for word in re.findall(r"[a-z]+", text):
        if word == "heat" and "HeatPumps" in found:
            continue  # "heat pump" is not an extreme-heat story
        if word in WORD_TAGS:
            found.append(WORD_TAGS[word])
    return finalize_tags(found, defaults=defaults)


def hashtag_prompt(title, description):
    return (
        "Generate exactly 3 hashtags for this climate or energy news article.\n"
        "Rules: specific topics from the article; CamelCase; no '#'; "
        "avoid the bare words 'Climate' and 'Energy'; no generic words like News, Report, Article, Update. "
        "Return ONLY the 3 hashtags, comma-separated, nothing else.\n"
        "Example: RenewableEnergy,CarbonCapture,ClimatePolicy\n\n"
        f"Title: {strip_html(title)}\n\nSummary: {strip_html(description)[:1500]}"
    )


def call_gemini(prompt, api_key, model):
    from google import genai  # google-genai SDK (google-generativeai is end-of-life)

    client = genai.Client(api_key=api_key)
    return client.models.generate_content(model=model, contents=prompt).text


def call_ollama(prompt, api_key, model):
    """Call Ollama Cloud's hosted API directly; no local Ollama install is needed."""
    resp = requests.post(
        OLLAMA_CHAT_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False},
        timeout=OLLAMA_TIMEOUT,
    )
    if not resp.ok:
        # The body says why (bad key, unknown or retired model, usage limit).
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()["message"]["content"]


# name -> (label, API key variable, model variable, default model, call function)
LLM_PROVIDERS = {
    "gemini": ("Gemini", "GEMINI_API_KEY", "GEMINI_MODEL", "gemini-flash-latest", call_gemini),
    "ollama": ("Ollama Cloud", "OLLAMA_API_KEY", "OLLAMA_MODEL", "gpt-oss:20b", call_ollama),
}


def provider_order():
    """LLM_PROVIDER goes first; the other provider stays as a backup if it has a key."""
    preferred = (os.environ.get("LLM_PROVIDER") or "gemini").strip().lower()
    if preferred not in LLM_PROVIDERS:
        print(f"Unknown LLM_PROVIDER {preferred!r}, using gemini first.")
        preferred = "gemini"
    return [preferred] + [name for name in LLM_PROVIDERS if name != preferred]


def llm_hashtags(title, description):
    """Try each provider that has an API key; None means use the keyword fallback."""
    prompt = hashtag_prompt(title, description)
    for name in provider_order():
        label, key_var, model_var, default_model, call = LLM_PROVIDERS[name]
        api_key = (os.environ.get(key_var) or "").strip()
        if not api_key:
            continue
        model = (os.environ.get(model_var) or "").strip() or default_model
        try:
            raw = (call(prompt, api_key, model) or "").strip()
        except Exception as e:  # noqa: BLE001 - any LLM problem falls through to the next option
            print(f"{label} hashtag generation failed ({model}): {e}")
            continue
        print(f"{label} ({model}) returned: {raw!r}")
        tags = [t for t in re.split(r"[,\n]", raw) if t.strip()]
        if tags:
            return tags
    return None


def generate_hashtags(title, description, defaults=CLIMATE_HASHTAGS):
    tags = llm_hashtags(title, description)
    if tags:
        result = finalize_tags(tags + basic_hashtags(title, description, defaults), defaults=defaults)
    else:
        result = basic_hashtags(title, description, defaults)
    print(f"Hashtags: {result}")
    return result


# --- Feeds -------------------------------------------------------------------

def fetch_feed(url):
    """Fetch with a timeout and a real User-Agent (feedparser's own fetcher has no timeout)."""
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    if feed.bozo and not feed.entries:
        raise RuntimeError(f"Could not parse feed: {feed.bozo_exception}")
    return feed


def fetch_guardian(tag, api_key):
    """Read a tag from the Guardian Open Platform API, in the same shape as an RSS feed."""
    params = {"tag": tag, "order-by": "newest", "page-size": 20, "show-fields": "trailText", "api-key": api_key}
    try:
        resp = requests.get(GUARDIAN_API_URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
    except requests.RequestException as e:
        # The message would contain the full URL, key included, and these logs are public.
        raise RuntimeError(f"Guardian API request failed ({type(e).__name__})") from None
    if not resp.ok:
        raise RuntimeError(f"Guardian API returned HTTP {resp.status_code}; check GUARDIAN_API_KEY")
    entries = []
    for item in resp.json()["response"]["results"]:
        entry = feedparser.FeedParserDict(
            title=item["webTitle"], link=item["webUrl"],
            summary=(item.get("fields") or {}).get("trailText") or "",
        )
        if item.get("webPublicationDate"):
            entry["published_parsed"] = time.strptime(item["webPublicationDate"], "%Y-%m-%dT%H:%M:%SZ")
        entries.append(entry)
    return feedparser.FeedParserDict(entries=entries)


def fetch_source(feed_config):
    api_key = (os.environ.get("GUARDIAN_API_KEY") or "").strip()
    if feed_config.get("guardian_tag") and api_key:
        return fetch_guardian(feed_config["guardian_tag"], api_key)
    return fetch_feed(feed_config["url"])


def entry_summary(entry):
    return entry.get("summary") or entry.get("description") or ""


def matches_filter(feed_config, entry):
    pattern = feed_config.get("filter")
    if pattern is None:
        return True
    return bool(pattern.search(f"{strip_html(entry.get('title'))} {strip_html(entry_summary(entry))}"))


def title_key(title):
    """Normalized headline, to spot one story published by two sister sites."""
    return " ".join(re.findall(r"\w+", strip_html(title).lower()))


def entry_published(entry):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)


# --- Post building -----------------------------------------------------------

def truncate(text, limit):
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def build_post(title, link, hashtags):
    """Return an atproto TextBuilder: title, clickable 'Read more' link, clickable hashtags.
    TextBuilder computes the UTF-8 byte offsets for the facets."""
    from atproto import client_utils

    tag_text = " ".join(f"#{t}" for t in hashtags)
    fixed = len("\n\nRead more\n\n") + len(tag_text)
    title = truncate(title, MAX_GRAPHEMES - fixed)

    tb = client_utils.TextBuilder()
    tb.text(f"{title}\n\n")
    tb.link("Read more", link)
    tb.text("\n\n")
    for i, tag in enumerate(hashtags):
        if i:
            tb.text(" ")
        tb.tag(f"#{tag}", tag)
    return tb


def newsletter_subject(title):
    """Drop the ' | Delta T' suffix the subject lines carry."""
    return re.sub(r"\s*[|\u2013\u2014-]\s*" + re.escape(NEWSLETTER["name"]) + r"\s*$", "", strip_html(title)).strip()


def build_newsletter_post(title, link, newsletter=None):
    """'New in Delta T: <subject>', the blurb, 'Read the issue · Subscribe free', hashtags."""
    from atproto import client_utils

    nl = newsletter or NEWSLETTER
    lead = f"New in {nl['name']}: "
    tags = nl["hashtags"]
    tail = f"\n\n{nl['blurb']}\n\nRead the issue · Subscribe free\n\n" + " ".join(f"#{t}" for t in tags)
    subject = truncate(newsletter_subject(title), MAX_GRAPHEMES - len(lead) - len(tail))

    tb = client_utils.TextBuilder()
    tb.text(f"{lead}{subject}\n\n{nl['blurb']}\n\n")
    tb.link("Read the issue", link)
    tb.text(" · ")
    tb.link("Subscribe free", nl["subscribe_url"])
    tb.text("\n\n")
    for i, tag in enumerate(tags):
        if i:
            tb.text(" ")
        tb.tag(f"#{tag}", tag)
    return tb


def fetch_og_image(link):
    try:
        from bs4 import BeautifulSoup

        page = requests.get(link, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
        page.raise_for_status()
        soup = BeautifulSoup(page.text, "html.parser")
        tag = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
        if not tag or not tag.get("content"):
            return None
        img = requests.get(tag["content"], headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT)
        img.raise_for_status()
        if len(img.content) > MAX_THUMB_BYTES:
            print("og:image too large for a Bluesky thumbnail, skipping image.")
            return None
        return img.content
    except Exception as e:  # noqa: BLE001 - a missing card image should never block a post
        print(f"Could not fetch preview image: {e}")
        return None


def build_link_card(client, title, link, description):
    from atproto import models

    thumb = None
    image = fetch_og_image(link)
    if image:
        try:
            thumb = client.upload_blob(image).blob
        except Exception as e:  # noqa: BLE001
            print(f"Thumbnail upload failed: {e}")
    return models.AppBskyEmbedExternal.Main(
        external=models.AppBskyEmbedExternal.External(
            uri=link,
            title=truncate(strip_html(title), 300),
            description=truncate(strip_html(description), 300),
            thumb=thumb,
        )
    )


# --- Main --------------------------------------------------------------------

def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def last_topic(posted_entries):
    """Topic of the most recent post; None if it was recorded before topics existed."""
    if not posted_entries:
        return None
    return max(posted_entries.values(), key=lambda rec: rec.get("date_posted") or "").get("topic")


def topic_last_posted(posted_entries):
    """When each topic last got a post (ISO strings compare correctly)."""
    last = {}
    for rec in posted_entries.values():
        topic, when = rec.get("topic"), rec.get("date_posted") or ""
        if topic and when > last.get(topic, ""):
            last[topic] = when
    return last


def alternate_topics(candidates, previous=None, last_posted=None):
    """Rotate topics: never the same topic twice in a row while another is waiting, and
    otherwise the topic that has gone longest without a post, so a quiet topic such as
    energy management isn't crowded out. Oldest first within each topic.
    Each candidate is (published, entry, link, feed_config)."""
    last_posted = dict(last_posted or {})
    queues = {}
    for c in sorted(candidates, key=lambda c: c[0]):
        queues.setdefault(c[3]["topic"], []).append(c)
    ordered, step = [], 0
    while queues:
        choices = [t for t in queues if t != previous] or list(queues)
        previous = min(choices, key=lambda t: (last_posted.get(t, ""), queues[t][0][0]))
        ordered.append(queues[previous].pop(0))
        step += 1
        last_posted[previous] = f"~{step:06d}"  # sorts after any real timestamp
        if not queues[previous]:
            del queues[previous]
    return ordered


def random_offsets(count, window_minutes):
    """Sorted random moments, in seconds from now, one per post."""
    return sorted(random.uniform(0, max(0, window_minutes) * 60) for _ in range(count))


def main():
    dry_run = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
    max_posts = env_int("MAX_POSTS_PER_RUN", 2)
    max_age = timedelta(days=env_int("MAX_ENTRY_AGE_DAYS", 3))
    retention_days = env_int("RETENTION_DAYS", 120)

    client = None
    if not dry_run:
        handle = os.environ.get("BLUESKY_HANDLE", "").strip().lstrip("@")
        password = os.environ.get("BLUESKY_PASSWORD", "").strip()
        if not handle or not password:
            print("ERROR: BLUESKY_HANDLE and BLUESKY_PASSWORD must be set.")
            return 1
        from atproto import Client

        client = Client()
        print(f"Logging in to Bluesky as {handle}...")
        try:
            client.login(handle, password)
        except Exception as e:  # noqa: BLE001
            # Previously this was swallowed and the job still went green.
            print(f"ERROR: Bluesky login failed: {e}")
            print("Use an app password (Settings > Privacy and security > App passwords).")
            return 1
        print("Login OK.")
    else:
        print("DRY_RUN: not logging in or posting.")

    posted = load_posted_entries()

    now = datetime.now(timezone.utc)
    candidates, feed_errors, feed_keys = [], 0, set()
    seen_titles = {title_key(rec.get("title")) for rec in posted.values()} - {""}
    for feed_config in FEEDS:
        url = feed_config["url"]
        try:
            feed = fetch_source(feed_config)
        except Exception as e:  # noqa: BLE001
            feed_errors += 1
            print(f"ERROR fetching {url}: {e}")
            continue
        print(f"{url}: {len(feed.entries)} entries")
        for entry in feed.entries:
            link = (entry.get("link") or "").strip()
            if not link:
                continue
            feed_keys.add(entry_key(link))
            if entry_key(link) in posted:
                continue
            published = entry_published(entry)
            if published and now - published > max_age:
                continue
            if not matches_filter(feed_config, entry):
                continue
            key = title_key(entry.get("title"))
            if key and key in seen_titles:
                continue
            seen_titles.add(key)
            candidates.append((published or now, entry, link, feed_config))

    # Newest unposted Delta T issue, if one went out within MAX_ENTRY_AGE_DAYS.
    newsletter_post = None
    try:
        issues = fetch_feed(NEWSLETTER["url"]).entries
        print(f"{NEWSLETTER['url']}: {len(issues)} issues")
        fresh = []
        for entry in issues:
            link = (entry.get("link") or "").strip()
            if not link:
                continue
            feed_keys.add(entry_key(link))
            published = entry_published(entry)
            if entry_key(link) in posted or not published or now - published > max_age:
                continue
            fresh.append((published, entry, link, NEWSLETTER))
        if fresh:
            newsletter_post = max(fresh, key=lambda c: c[0])
    except Exception as e:  # noqa: BLE001 - never let the newsletter feed stop news posts
        print(f"ERROR fetching newsletter feed: {e}")

    before = len(posted)
    posted = prune_posted_entries(posted, retention_days, keep_keys=feed_keys)
    print(f"Tracking {len(posted)} entries (pruned {before - len(posted)} older than {retention_days} days).")

    # Rotate climate, energy and energy management; cap per run to avoid floods.
    news_posted = {k: v for k, v in posted.items() if v.get("topic") != NEWSLETTER["topic"]}
    candidates = alternate_topics(candidates, last_topic(news_posted), topic_last_posted(news_posted))
    if len(candidates) > max_posts:
        print(f"{len(candidates)} new entries; posting {max_posts} this run.")
    batch = candidates[:max_posts]
    if newsletter_post:
        batch.insert(0, newsletter_post)
    # Nothing new means an empty batch, so the job ends without waiting.
    offsets = random_offsets(len(batch), 0 if dry_run else env_int("POST_WINDOW_MINUTES", 0))
    start = time.monotonic()
    new_posts, post_errors = 0, 0
    for offset, (_, entry, link, feed_config) in zip(offsets, batch):
        wait = offset - (time.monotonic() - start)
        if wait > 0:
            print(f"\nWaiting {wait / 60:.1f} min before the next post.", flush=True)
            time.sleep(wait)
        title = strip_html(entry.get("title") or "Untitled")
        desc = entry_summary(entry)
        print(f"\n> {title}")
        if feed_config is NEWSLETTER:
            hashtags = NEWSLETTER["hashtags"]
            text = build_newsletter_post(title, link)
            desc = NEWSLETTER["blurb"]
        else:
            hashtags = generate_hashtags(title, desc, feed_config["hashtags"])
            text = build_post(title, link, hashtags)
        print(text.build_text())

        if dry_run:
            continue
        try:
            embed = build_link_card(client, title, link, desc)
            response = client.send_post(text=text, embed=embed)
        except Exception as e:  # noqa: BLE001
            post_errors += 1
            print(f"ERROR posting '{title}': {e}")
            traceback.print_exc()
            continue

        posted[entry_key(link)] = {
            "title": title,
            "link": link,
            "topic": feed_config["topic"],
            "date_posted": datetime.now(timezone.utc).isoformat(),
            "hashtags": [f"#{t}" for t in hashtags],
            "post_uri": getattr(response, "uri", None),
        }
        save_posted_entries(posted)
        new_posts += 1
        print(f"Posted: {response.uri}")
        time.sleep(3)

    if not dry_run:
        save_posted_entries(posted)
    print(f"\nDone. Posted {new_posts}, post errors {post_errors}, feed errors {feed_errors}.")

    # Fail the job when something is genuinely wrong, so GitHub emails you.
    if feed_errors == len(FEEDS) or (post_errors and not new_posts):
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
