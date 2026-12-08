"""IGDB profiles for Twitch-tracked games the site has no Steam page for.

The site gives these games a simple game page (cover, name, platforms,
release, summary, official links). Pure rules only: which games need one,
the IGDB fields read, how an IGDB row becomes a small public profile, and how
a newly fetched state merges into the published file. Profiles are derived
data that every collection can fetch again, so malformed entries are dropped
rather than stopping a publication.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlsplit

from radar_backend.domain.twitch_newness import parse_timestamp

PROFILES_KEY = "twitch_profiles_state"
SCHEMA_VERSION = 1
# An ended game keeps its page while it is recent on the site's Twitch pages.
RECENT_DAYS = 90
BATCH_SIZE = 100
SUMMARY_LIMIT = 1200
NAME_LIMIT = 240
LIST_LIMIT = 8
# Only fields the console collector already reads from IGDB.
FIELDS = (
    "id,name,url,summary,storyline,first_release_date,platforms.id,platforms.name,"
    "release_dates.date,release_dates.human,release_dates.platform.id,release_dates.date_format.format,"
    "release_dates.status.name,release_dates.release_region.region,genres.name,themes.name,"
    "involved_companies.company.name,involved_companies.developer,involved_companies.publisher,"
    "game_localizations.name,game_localizations.region.identifier,alternative_names.name,"
    "alternative_names.comment,cover.url,artworks.image_id,screenshots.image_id,websites.url"
)
# Adult games keep their names and dates; their summary and images stay out.
WITHHELD_THEMES = frozenset({"Erotic"})
# IGDB date formats, as the console collector reads them; others are unknown.
PRECISIONS = {"YYYYMMMMDD": "day", "YYYYMMDD": "day", "YYYYMMMM": "month", "YYYYMM": "month", "YYYY": "year",
              "YYYYQ1": "quarter", "YYYYQ2": "quarter", "YYYYQ3": "quarter", "YYYYQ4": "quarter"}
STORE_HOSTS = (
    ("steam", ("store.steampowered.com",)),
    ("epic", ("store.epicgames.com", "epicgames.com")),
    ("gog", ("gog.com",)),
    ("playstation", ("store.playstation.com",)),
    ("xbox", ("xbox.com",)),
    ("app_store", ("apps.apple.com", "itunes.apple.com")),
    ("google_play", ("play.google.com",)),
    ("itch", ("itch.io",)),
)
# Community and reference sites are not the game's own page.
OTHER_HOSTS = (
    "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com", "youtu.be", "twitch.tv",
    "discord.gg", "discord.com", "reddit.com", "tiktok.com", "weibo.com", "bilibili.com", "wikipedia.org",
    "fandom.com", "wikia.com", "vk.com", "linkedin.com", "threads.net", "bsky.app", "t.me", "line.me",
    "steamcommunity.com", "igdb.com", "mobygames.com", "metacritic.com", "patreon.com", "kickstarter.com",
    "github.com", "store.nintendo.com",
)
WEBSITE_KINDS = frozenset({"official", "nintendo", *(kind for kind, _ in STORE_HOSTS)})
_HAN = re.compile(r"[㐀-䶿一-鿿]")
_KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
_IMAGE_ID = re.compile(r"[a-z0-9]{1,40}")
_COVER = re.compile(r"^(?:https:)?//images\.igdb\.com/igdb/image/upload/t_[a-z0-9_]+/([a-z0-9]{1,40})\.(?:jpg|png)$")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
PROFILE_KEYS = frozenset({
    "twitch_game_id", "igdb_id", "name", "name_zh_tw", "igdb_url", "summary", "summary_source",
    "cover_image_id", "art_image_id", "platforms", "first_release_date", "releases", "genres",
    "themes", "developers", "publishers", "websites", "content_withheld", "updated_at",
})
# Every Steam product IGDB lists for the game (2026-12-08, the owner's 34 games:
# a game whose IGDB lists exactly one gets that Steam version's page, content
# backend). websites keeps one link per store, so it cannot tell. A profile
# fetched before this field has none: absent means not known, never "none".
OPTIONAL_KEYS = frozenset({"steam_appids"})
STEAM_LIMIT = 32
STEAM_APP = re.compile(r"(?:https?:)?//store\.steampowered\.com/app/([1-9][0-9]{0,9})(?:[/?#].*)?", re.IGNORECASE)


def _moment(value):
    try:
        return parse_timestamp(value)
    except (TypeError, ValueError):
        return None


def _text(value, limit):
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value.replace("\u0000", "")).strip()
    return text[:limit] if text else None


def _paragraphs(value, limit):
    """IGDB prose with its paragraph breaks, without control characters."""
    if not isinstance(value, str):
        return None
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in value.replace("\r", "\n").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    text = "".join(char for char in text if char == "\n" or ord(char) >= 32)
    if not text:
        return None
    if len(text) > limit:
        cut = text[:limit]
        text = cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut
        text = text.rstrip(" ,;:") + "…"
    return text


def _names(rows, limit=LIST_LIMIT):
    names = []
    for row in rows if isinstance(rows, list) else []:
        name = _text(row.get("name") if isinstance(row, dict) else None, 120)
        if name and name not in names:
            names.append(name)
    return names[:limit]


def _host_matches(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _https(value):
    if not isinstance(value, str) or len(value) > 500:
        return None
    url = "https:" + value if value.startswith("//") else value
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.port not in (None, 443) or any(char.isspace() for char in url)):
        return None
    return url


def website_kind(url):
    host = (urlsplit(url).hostname or "").lower()
    for kind, domains in STORE_HOSTS:
        if _host_matches(host, domains):
            return kind
    if re.search(r"(?:^|\.)nintendo\.(?:com|co\.jp|co\.uk|de|fr|es|it|nl|com\.hk|com\.au|co\.kr)$", host):
        return "nintendo"
    if _host_matches(host, OTHER_HOSTS):
        return None
    return "official"


def _websites(rows):
    found = []
    for row in rows if isinstance(rows, list) else []:
        url = _https(row.get("url") if isinstance(row, dict) else None)
        kind = website_kind(url) if url else None
        if kind and all(item["url"] != url for item in found):
            found.append({"kind": kind, "url": url})
    # Regional duplicates of the same store add nothing; a few official sites may.
    result, seen = [], set()
    for item in found:
        if item["kind"] != "official" and item["kind"] in seen:
            continue
        if item["kind"] == "official" and sum(entry["kind"] == "official" for entry in result) >= 3:
            continue
        seen.add(item["kind"])
        result.append(item)
    return result[:LIST_LIMIT]


def steam_appids(rows):
    """The distinct Steam products IGDB's websites name, smallest first."""
    found = set()
    for row in rows if isinstance(rows, list) else []:
        url = row.get("url") if isinstance(row, dict) else None
        match = STEAM_APP.fullmatch(url.strip()) if isinstance(url, str) and len(url) <= 500 else None
        if match:
            found.add(int(match[1]))
    return sorted(found)[:STEAM_LIMIT]


def _chinese(value):
    return bool(value and _HAN.search(value) and not _KANA.search(value) and "<" not in value and ">" not in value)


def _traditional_comment(comment):
    if not isinstance(comment, str):
        return False
    label = comment.lower().replace("_", "-")
    if re.search(r"\b(?:unofficial|fan translation|working title)\b", label):
        return False
    traditional = re.search(r"\bzh-(?:tw|hk|hant)\b|繁體|繁中|traditional chinese|chinese traditional|chinese.*(?:taiwan|hong kong)", label)
    simplified = re.search(r"\bzh-(?:cn|hans)\b|簡體|简体|簡中|简中|simplified chinese|chinese simplified", label)
    return bool(traditional and not simplified)


def traditional_name(row):
    """A Traditional Chinese title IGDB states; Simplified titles are not converted here."""
    for item in row.get("game_localizations") or [] if isinstance(row.get("game_localizations"), list) else []:
        region = item.get("region") if isinstance(item, dict) else None
        locale = str(region.get("identifier") or "").lower().replace("_", "-") if isinstance(region, dict) else ""
        name = _text(item.get("name"), NAME_LIMIT) if isinstance(item, dict) else None
        if locale in {"zh-tw", "zh-hant", "zh-hk"} and _chinese(name):
            return name
    for item in row.get("alternative_names") or [] if isinstance(row.get("alternative_names"), list) else []:
        name = _text(item.get("name"), NAME_LIMIT) if isinstance(item, dict) else None
        if _chinese(name) and _traditional_comment(item.get("comment")):
            return name
    return None


def _day(value):
    if type(value) is not int or not 0 < value < 32503680000:
        return None
    return datetime.fromtimestamp(value, timezone.utc).date().isoformat()


def _releases(row):
    """Each platform's earliest dated release, then platforms with no date yet."""
    best = {}
    for item in row.get("release_dates") or [] if isinstance(row.get("release_dates"), list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("platform"), dict):
            continue
        platform = item["platform"].get("id")
        if type(platform) is not int or platform <= 0:
            continue
        form = item.get("date_format") if isinstance(item.get("date_format"), dict) else {}
        label = str(form.get("format") or "").upper().replace(" ", "")
        precision = PRECISIONS.get(label, "unknown")
        day = _day(item.get("date")) if precision != "unknown" else None
        if day is None:
            precision = "unknown"
        status = item.get("status") if isinstance(item.get("status"), dict) else {}
        region = item.get("release_region") if isinstance(item.get("release_region"), dict) else {}
        release = {"platform_id": platform, "date": day, "precision": precision,
                   "human": _text(item.get("human"), 40), "region": _text(region.get("region"), 40),
                   "status": _text(status.get("name"), 40)}
        current = best.get(platform)
        rank = (day is None, day or "", precision != "day")
        if current is None or rank < (current["date"] is None, current["date"] or "", current["precision"] != "day"):
            best[platform] = release
    return sorted(best.values(), key=lambda item: (item["date"] is None, item["date"] or "", item["platform_id"]))[:12]


def _image_id(value):
    return value if isinstance(value, str) and _IMAGE_ID.fullmatch(value) else None


def _first_image(rows):
    for row in rows if isinstance(rows, list) else []:
        image = _image_id(row.get("image_id") if isinstance(row, dict) else None)
        if image:
            return image
    return None


def _companies(row, role):
    names = []
    for item in row.get("involved_companies") or [] if isinstance(row.get("involved_companies"), list) else []:
        if not isinstance(item, dict) or item.get(role) is not True or not isinstance(item.get("company"), dict):
            continue
        name = _text(item["company"].get("name"), 120)
        if name and name not in names:
            names.append(name)
    return names[:LIST_LIMIT]


def _igdb_url(value):
    url = _https(value)
    if not url:
        return None
    parsed = urlsplit(url)
    return url if parsed.hostname in {"www.igdb.com", "igdb.com"} and parsed.path.startswith("/games/") else None


def profile_query(igdb_ids):
    ids = ",".join(str(int(value)) for value in igdb_ids)
    return f"fields {FIELDS}; where id = ({ids}); limit {len(igdb_ids)};"


def profile_targets(tracking, steam_catalog, now):
    """Twitch game ID -> IGDB ID for tracked games with no Steam page.

    Active games and games that ended in the last RECENT_DAYS; a Steam AppID
    listed in the site's catalog already has its own game page.
    """
    games = tracking.get("games") if isinstance(tracking, dict) else None
    if not isinstance(games, dict):
        return {}
    listed = {str(row.get("appid")) for row in (steam_catalog or {}).get("games") or []
              if isinstance(row, dict) and row.get("appid") is not None} if isinstance(steam_catalog, dict) else set()
    targets = {}
    for twitch_id, entry in games.items():
        if not isinstance(entry, dict) or not isinstance(twitch_id, str) or not twitch_id.isdigit():
            continue
        status = entry.get("status")
        if status == "expired":
            seen = _moment(entry.get("last_seen_at"))
            if seen is None or now - seen > timedelta(days=RECENT_DAYS):
                continue
        elif status != "active":
            continue
        observation = entry.get("last_observation") if isinstance(entry.get("last_observation"), dict) else {}
        igdb = str(entry.get("igdb_id") or observation.get("igdb_id") or "")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", igdb):
            continue
        sources = entry.get("tracking_sources") if isinstance(entry.get("tracking_sources"), dict) else {}
        appids = {key.split(":", 1)[1] for key in sources if isinstance(key, str) and key.startswith("steam:")}
        for match in entry.get("steam_matches") or observation.get("steam_matches") or []:
            if isinstance(match, dict) and match.get("steam_appid") is not None:
                appids.add(str(match["steam_appid"]))
        if appids & listed:
            continue
        targets[twitch_id] = igdb
    return targets


def build_profile(row, twitch_id, checked_at):
    """The public profile of one IGDB game row, or None when it is unusable."""
    if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
        return None
    name = _text(row.get("name"), NAME_LIMIT)
    if not name:
        return None
    themes = _names(row.get("themes"))
    withheld = bool(WITHHELD_THEMES.intersection(themes))
    summary, source = None, None
    if not withheld:
        for field in ("summary", "storyline"):
            summary = _paragraphs(row.get(field), SUMMARY_LIMIT)
            if summary:
                source = "igdb_" + field
                break
    cover = row.get("cover") if isinstance(row.get("cover"), dict) else {}
    match = _COVER.match(cover.get("url") or "") if isinstance(cover.get("url"), str) else None
    platforms = sorted({item["id"]: _text(item.get("name"), 120) for item in row.get("platforms") or []
                        if isinstance(item, dict) and type(item.get("id")) is int and item["id"] > 0
                        and _text(item.get("name"), 120)}.items()) if isinstance(row.get("platforms"), list) else []
    releases = _releases(row)
    first = _day(row.get("first_release_date")) or next(
        (item["date"] for item in releases if item["precision"] == "day"), None)
    return {
        "twitch_game_id": twitch_id,
        "igdb_id": row["id"],
        "name": name,
        "name_zh_tw": traditional_name(row),
        "igdb_url": _igdb_url(row.get("url")),
        "summary": summary,
        "summary_source": source,
        "cover_image_id": None if withheld or not match else match.group(1),
        "art_image_id": None if withheld else _first_image(row.get("artworks")) or _first_image(row.get("screenshots")),
        "platforms": [{"id": platform, "name": label} for platform, label in platforms][:12],
        "first_release_date": first,
        "releases": releases,
        "genres": _names(row.get("genres")),
        "themes": [theme for theme in themes if theme not in WITHHELD_THEMES],
        "developers": _companies(row, "developer"),
        "publishers": _companies(row, "publisher"),
        "websites": _websites(row.get("websites")),
        "steam_appids": steam_appids(row.get("websites")),
        "content_withheld": withheld,
        "updated_at": checked_at,
    }


def _strings(value, limit, size):
    return (isinstance(value, list) and len(value) <= limit
            and all(isinstance(item, str) and 0 < len(item) <= size for item in value)
            and len(set(value)) == len(value))


def _optional(value, kind, size=None):
    return value is None or isinstance(value, kind) and (size is None or 0 < len(value) <= size)


def valid_profile(twitch_id, profile):
    """Strict types, so the site can render a profile without guessing."""
    if (not isinstance(twitch_id, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", twitch_id)
            or not isinstance(profile, dict) or not PROFILE_KEYS <= set(profile) <= PROFILE_KEYS | OPTIONAL_KEYS
            or profile["twitch_game_id"] != twitch_id
            or type(profile["igdb_id"]) is not int or profile["igdb_id"] <= 0
            or not isinstance(profile["name"], str) or not 0 < len(profile["name"]) <= NAME_LIMIT
            or not _optional(profile["name_zh_tw"], str, NAME_LIMIT)
            or not (profile["igdb_url"] is None or _igdb_url(profile["igdb_url"]) == profile["igdb_url"])
            or not _optional(profile["summary"], str, SUMMARY_LIMIT + 1)
            or profile["summary_source"] not in {None, "igdb_summary", "igdb_storyline"}
            or (profile["summary"] is None) != (profile["summary_source"] is None)
            or not (profile["cover_image_id"] is None or _image_id(profile["cover_image_id"]))
            or not (profile["art_image_id"] is None or _image_id(profile["art_image_id"]))
            or type(profile["content_withheld"]) is not bool
            or profile["content_withheld"] and any(profile[key] is not None for key in ("summary", "cover_image_id", "art_image_id"))
            or not (profile["first_release_date"] is None or isinstance(profile["first_release_date"], str)
                    and _DAY.fullmatch(profile["first_release_date"]))
            or not _strings(profile["genres"], LIST_LIMIT, 120) or not _strings(profile["themes"], LIST_LIMIT, 120)
            or not _strings(profile["developers"], LIST_LIMIT, 120) or not _strings(profile["publishers"], LIST_LIMIT, 120)
            or _moment(profile["updated_at"]) is None):
        return False
    platforms = profile["platforms"]
    if (not isinstance(platforms, list) or len(platforms) > 12
            or any(not isinstance(item, dict) or set(item) != {"id", "name"} or type(item["id"]) is not int
                   or item["id"] <= 0 or not isinstance(item["name"], str) or not 0 < len(item["name"]) <= 120
                   for item in platforms)
            or len({item["id"] for item in platforms}) != len(platforms)):
        return False
    releases = profile["releases"]
    if (not isinstance(releases, list) or len(releases) > 12
            or any(not isinstance(item, dict)
                   or set(item) != {"platform_id", "date", "precision", "human", "region", "status"}
                   or type(item["platform_id"]) is not int or item["platform_id"] <= 0
                   or item["precision"] not in {"day", "month", "quarter", "year", "unknown"}
                   or (item["date"] is None) != (item["precision"] == "unknown")
                   or item["date"] is not None and not (isinstance(item["date"], str) and _DAY.fullmatch(item["date"]))
                   or any(not _optional(item[key], str, 40) for key in ("human", "region", "status"))
                   for item in releases)):
        return False
    appids = profile.get("steam_appids", [])
    if (not isinstance(appids, list) or len(appids) > STEAM_LIMIT or appids != sorted(set(appids))
            or any(type(appid) is not int or not 0 < appid < 10 ** 10 for appid in appids)):
        return False
    websites = profile["websites"]
    return (isinstance(websites, list) and len(websites) <= LIST_LIMIT
            and all(isinstance(item, dict) and set(item) == {"kind", "url"} and item["kind"] in WEBSITE_KINDS
                    and _https(item["url"]) == item["url"] and website_kind(item["url"]) == item["kind"]
                    for item in websites))


def normalize_profiles_state(value):
    """A clean state: malformed entries are dropped, never repaired."""
    valid = isinstance(value, dict) and value.get("schema_version") == SCHEMA_VERSION and isinstance(value.get("games"), dict)
    games = value["games"] if valid else {}
    updated = value.get("updated_at") if valid and _moment(value.get("updated_at")) else None
    return {"schema_version": SCHEMA_VERSION, "updated_at": updated,
            "games": {twitch_id: profile for twitch_id, profile in sorted(games.items(), key=lambda item: str(item[0]).zfill(16))
                      if valid_profile(twitch_id, profile)}}


def _content(profile):
    return {key: value for key, value in profile.items() if key != "updated_at"}


def merge_profiles_state(existing, incoming, tracking=None):
    """Keep each game's published profile unless a newer fetch differs.

    An unchanged profile keeps its date, so an hour with no IGDB change
    rewrites nothing; an older fetch never replaces a newer one. A game the
    tracking registry no longer holds (or excluded) loses its profile.
    """
    old = normalize_profiles_state(existing)
    new = normalize_profiles_state(incoming)
    registry = tracking.get("games") if isinstance(tracking, dict) and isinstance(tracking.get("games"), dict) else None
    games = {}
    for twitch_id in sorted(set(old["games"]) | set(new["games"]), key=lambda value: value.zfill(16)):
        entry = registry.get(twitch_id) if registry is not None else {}
        if registry is not None and (not isinstance(entry, dict) or entry.get("status") == "excluded"):
            continue
        before, after = old["games"].get(twitch_id), new["games"].get(twitch_id)
        if after is None or before is not None and (
                _content(before) == _content(after)
                or _moment(after["updated_at"]) <= _moment(before["updated_at"])):
            games[twitch_id] = before
        else:
            games[twitch_id] = after
    changed = games != old["games"]
    updated = (new["updated_at"] or old["updated_at"]) if changed or old["updated_at"] is None else old["updated_at"]
    return {"schema_version": SCHEMA_VERSION, "updated_at": updated, "games": games}
