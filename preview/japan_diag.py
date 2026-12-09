"""Why the listed NS/NS2 versions coming up have no Japan eShop product: read-only.

Loads the stored ledger, rebuilds the console list with igdb-backend main (no
network), then for every upcoming NS/NS2 version without a Japan eShop product
searches Nintendo Japan's software search with the names the collection uses
today (nintendo_japan.queries) and with other names the game is known by
(IGDB aliases and localizations, its Taiwan/Hong Kong eShop titles, its US eShop
product names, its software codes), and prints what each search returned and
whether today's exact matching (nintendo_japan.match) finds the version.
Nothing is written anywhere. Prints DIAG lines (one per game) and DIAGSUM.
"""
import difflib
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from nintendo_backend import nintendo_codes, nintendo_japan, nintendo_taiwan, official_store
from nintendo_backend.catalog import build_documents
from nintendo_backend.chinese_names import load_registry
from nintendo_backend.languages import load_combined_registry as load_language_registry
from nintendo_backend.persistence import decode_master
from nintendo_backend.taiwan_releases import load_combined_registry as load_release_registry
from scripts.publish import (CHINESE_NAME_REGISTRY, NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY,
                             PLAYSTATION_RELEASE_REGISTRY, TAIWAN_RELEASE_REGISTRY)

MAX_REQUESTS = int(sys.argv[1]) if len(sys.argv) > 1 else 320
PAUSE = 1.0
master = decode_master(json.loads(Path("input/nintendo_master.json").read_text(encoding="utf-8")))
now = datetime.now(timezone.utc).replace(microsecond=0)
checked_at = now.isoformat().replace("+00:00", "Z")
today = now.astimezone(ZoneInfo("Asia/Taipei")).date()
rows = master["games"]
retained = sorted(row["igdb_id"] for row in rows.values() if not isinstance(row.get("raw"), dict))
built, catalog, _ = build_documents(
    [row["raw"] for row in rows.values() if isinstance(row.get("raw"), dict)], start=today, checked_at=checked_at,
    previous=master, source=master["source"], name_registry=load_registry(CHINESE_NAME_REGISTRY),
    release_registry=load_release_registry(TAIWAN_RELEASE_REGISTRY, PLAYSTATION_RELEASE_REGISTRY),
    language_registry=load_language_registry(NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY),
    retained_unavailable_ids=retained)

session = requests.Session()
session.trust_env = False
cache, counter = {}, {"requests": 0, "stopped": None}


def search(query):
    """The raw items Nintendo Japan's search returns for a query (cached), or a status string."""
    if query in cache:
        return cache[query]
    if counter["stopped"]:
        return counter["stopped"]
    if counter["requests"] >= MAX_REQUESTS:
        return "budget"
    if counter["requests"]:
        time.sleep(PAUSE)
    counter["requests"] += 1
    try:
        response = session.get(nintendo_japan.SEARCH_URL, params={"q": query, "limit": nintendo_japan.RESULT_LIMIT},
                               timeout=15, allow_redirects=False)
    except requests.RequestException as error:
        cache[query] = f"error {type(error).__name__}"
        return cache[query]
    if response.status_code == 429:
        counter["stopped"] = "rate_limited"
        return "rate_limited"
    if response.status_code != 200:
        cache[query] = f"http {response.status_code}"
        return cache[query]
    try:
        document = response.json()
    except ValueError:
        cache[query] = "not json"
        return cache[query]
    result = (document or {}).get("result") or {}
    cache[query] = {"document": document, "total": result.get("total"), "items": result.get("items") or []}
    return cache[query]


def us_names(state):
    """{platform: [the US eShop product names]} from the game's US pages (read live)."""
    names = {}
    for url, entry in ((state or {}).get("links") or {}).items():
        if not any(nintendo_codes.HARDWARE.get(code[:3]) for code in entry.get("codes") or []):
            continue
        try:
            response = session.get(url, timeout=20, allow_redirects=False,
                                   headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"})
            found = nintendo_codes.parse_product(response.text, url) if response.status_code == 200 else None
        except requests.RequestException:
            found = None
        for code, title in ((found or {}).get("titles") or {}).items():
            platform = nintendo_codes.HARDWARE.get(code[:3])
            if platform and title not in names.setdefault(platform, []):
                names[platform].append(title)
    return names


def item_brief(item):
    return {key: item.get(key) for key in ("title", "hard", "sform", "sctg", "sdate", "dsdate", "icode", "nsuid")}


def similar(title, names):
    key = nintendo_taiwan.normalize(title)
    if not key:
        return 0.0
    best = 0.0
    for name in names:
        if not name:
            continue
        if len(name) >= 4 and (name in key or key in name):
            best = max(best, 0.9)
        best = max(best, difflib.SequenceMatcher(None, key, name).ratio())
    return round(best, 2)


def why_not(item, platform, names, codes, anchor):
    """Why a raw item on the version's hardware is not the version (diagnostic only)."""
    product = nintendo_japan.parse_item(item)
    if product is None:
        if nintendo_japan.HARDWARE.get(item.get("hard")) is None:
            return "other hardware"
        if item.get("sform") not in nintendo_japan.FULL_GAME_FORMS or item.get("sctg") not in nintendo_japan.GAME_CATEGORIES:
            return f"not a full game (sform {item.get('sform')}, sctg {item.get('sctg')})"
        return f"no exact day (sdate {item.get('sdate')}, dsdate {item.get('dsdate')})"
    if product["platform"] != platform:
        return f"other hardware ({product['platform']})"
    reasons = []
    if date.fromisoformat(product["date"]) < today.replace(year=today.year - 1):
        reasons.append("older than a year")
    code_hit = bool(product.get("code")) and any(product["code"][:4] == code[:4] for code in codes)
    name_hit = bool(nintendo_japan.product_keys(product) & names)
    reasons.append("code matches" if code_hit else "code differs" if product.get("code") and codes else "no code to compare")
    reasons.append("name matches" if name_hit else "name differs")
    if anchor:
        reasons.append(f"{(date.fromisoformat(product['date']) - anchor).days:+d} days from IGDB's day")
    return ", ".join(reasons)


targets = []
for public in catalog["games"]:
    stored = built["games"].get(public["id"]) or {}
    row = master["games"].get(public["id"]) or {}
    raw = row.get("raw")
    if not isinstance(raw, dict):
        continue
    japan = stored.get(nintendo_japan.FIELD)
    codes_platforms = [p["code"] for p in public["platforms"] if p["code"] in nintendo_japan.PLATFORMS]
    missing = []
    for release in public["releases"]:
        code = release["platform"]
        if code in nintendo_japan.PLATFORMS and release["date"] >= today.isoformat():
            if not nintendo_japan.current(japan, code, checked_at)[0]:
                missing.append(release)
    if missing:
        targets.append((public, stored, row, raw, japan, codes_platforms, missing))

summary = []
for public, stored, row, raw, japan, versions, missing in sorted(targets, key=lambda item: item[6][0]["date"]):
    # As the collection does it (collect.igdb_days, nintendo_japan.lookup, is_due).
    igdb_days = {}
    for code in versions:
        release = next((r for r in public["releases"] if r["platform"] == code), None)
        official = release and release["source"] == "official_registry" and release.get("source_date")
        day = (release["source_date"] if official else release["date"]) if release else None
        igdb_days[code] = date.fromisoformat(day) if day else None
    shown = sorted(date.fromisoformat(r["date"]) for r in public["releases"] if r["platform"] in versions)
    upcoming = [day for day in shown if day >= today]
    release_day = upcoming[0] if upcoming else (shown[-1] if shown else None)
    code_state = stored.get(nintendo_codes.FIELD)
    codes = sorted(nintendo_codes.codes(code_state))
    names = nintendo_taiwan.game_keys(raw, row)
    state = japan or {}
    official = official_store.nintendo_products(stored.get(official_store.FIELD))
    current_queries = nintendo_japan.queries(raw)
    extra = []
    for item in raw.get("alternative_names") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            extra.append(("igdb alias" + (f" ({item.get('comment')})" if item.get("comment") else ""), item["name"]))
    for item in raw.get("game_localizations") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            region = (item.get("region") or {}).get("identifier") if isinstance(item.get("region"), dict) else None
            extra.append((f"igdb localization {region}", item["name"]))
    for platform, product in official:
        for title in product.get("titles") or []:
            extra.append((f"{platform} Taiwan/HK eShop title", title))
            pair = re.fullmatch(r"(.+?)\s*[（(]([^()（）]+)[)）]\s*", title.strip()) or re.fullmatch(r"(.+?)\s*[／/]\s*(.+)", title.strip())
            if pair:
                extra += [(f"{platform} Taiwan/HK title part", pair[1].strip()), (f"{platform} Taiwan/HK title part", pair[2].strip())]
    for platform, titles in us_names(code_state).items():
        extra += [(f"{platform} US eShop name", title) for title in titles]
    extra += [("software code", code) for code in codes]
    for field in ("name_zh_tw", "display_name"):
        if isinstance(row.get(field), str):
            extra.append((field, row[field]))
    seen_queries = set(current_queries)
    extra_queries = []
    for label, query in extra:
        query = " ".join(query.split())
        if query and query not in seen_queries:
            seen_queries.add(query)
            extra_queries.append((label, query))

    tried = []
    found_by = {}
    candidates = {code: {} for code in (r["platform"] for r in missing)}
    for label, query in [("collection query", q) for q in current_queries] + extra_queries:
        read = search(query)
        if isinstance(read, str):
            tried.append({"label": label, "query": query, "status": read})
            continue
        products = nintendo_japan.parse_results(read["document"]) or []
        matched = nintendo_japan.match(raw, row, products, igdb_days, today, codes)
        on_hardware = [item for item in read["items"] if nintendo_japan.HARDWARE.get((item or {}).get("hard"))]
        tried.append({"label": label, "query": query, "total": read["total"], "on_switch": len(on_hardware),
                      "matched": {code: f"{product['title']} {product['date']}" for code, product in matched.items()}})
        for code, product in matched.items():
            if code in candidates and code not in found_by:
                found_by[code] = {"label": label, "query": query, "title": product["title"], "date": product["date"],
                                  "code": product.get("code"), "nsuid": product.get("nsuid")}
        for item in on_hardware:
            for code in candidates:
                if nintendo_japan.HARDWARE.get(item.get("hard")) != code:
                    continue
                score = similar(item.get("title") or "", names)
                coded = bool(item.get("icode")) and any(str(item["icode"]).upper()[:4] == c[:4] for c in codes)
                if score >= 0.5 or coded:
                    key = (item.get("nsuid"), item.get("title"), item.get("sdate"))
                    if key not in candidates[code]:
                        candidates[code][key] = {**item_brief(item), "similar": score, "via": query,
                                                 "why_not": why_not(item, code, names, codes, igdb_days.get(code))}
    entry = {
        "id": public["id"], "name": public.get("display_name") or public.get("name_en"), "name_en": raw.get("name"),
        "versions": [{"platform": r["platform"], "date": r["date"], "source": r["source"], "region": r.get("region"),
                      "basis": r.get("date_basis")} for r in missing],
        "igdb_days": {code: day.isoformat() if day else None for code, day in igdb_days.items()},
        "japan_state": {"outcome": state.get("outcome"), "checked_at": state.get("checked_at"),
                        "attempted_at": state.get("attempted_at"),
                        "products": {code: (state.get(code) or {}).get("product") for code in nintendo_japan.PLATFORMS if state.get(code)}},
        "due_now": nintendo_japan.is_due(japan, release_day, today, set(codes)),
        "names": sorted(names), "collection_queries": current_queries, "codes": codes,
        "us_pages": sorted(((code_state or {}).get("links") or {}).keys()),
        "taiwan_hk": [{"platform": platform, "titles": product.get("titles"), "nsuid": product.get("nsuid"),
                       "matched_by": product.get("matched_by")} for platform, product in official],
        "tried": tried, "found_by": found_by,
        "candidates": {code: sorted(found.values(), key=lambda item: -item["similar"])[:6] for code, found in candidates.items()},
    }
    print("DIAG " + json.dumps(entry, ensure_ascii=False), flush=True)
    for release in missing:
        code = release["platform"]
        summary.append({"id": public["id"], "name": entry["name"], "platform": code, "date": release["date"],
                        "source": release["source"], "checked": state.get("checked_at"),
                        "found_by": found_by.get(code, {}).get("label"),
                        "found": found_by.get(code, {}).get("title"),
                        "candidates": len(candidates[code])})
print("DIAGSUM " + json.dumps({"checked_at": checked_at, "today": today.isoformat(), "requests": counter["requests"],
                               "stopped": counter["stopped"], "versions": summary}, ensure_ascii=False))
