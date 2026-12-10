"""Before merging igdb-backend eshop-program-id (2026-12-10, ticket
任天堂港日eShop程式ID對應): what the branch's collection changes for the NS/NS2
versions, read-only.

argv: the stored ledger, then each pass's output directory (the branch's
collection run twice the same day from it). Prints, as PREVIEW lines: each
pass's receipts, every published NS/NS2 version whose Taiwan/Hong Kong
product, its basis, its Japan eShop product, its shop link or its Taiwan day
changed from the stored ledger, the ticket's 「完成的樣子」 cases, the seven Asian
versions' software codes (US page against Nintendo Taiwan's), and the versions
the month deadline stops from the next day. Nothing is written back.
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from nintendo_backend import nintendo_apps, nintendo_codes, nintendo_japan, official_store
from nintendo_backend.nintendo_taiwan_search import NintendoTaiwanSearchClient
from nintendo_backend.persistence import decode_master
from scripts.publish import FILES, validate_bundle

STORED, PASSES = sys.argv[1], sys.argv[2:]
TODAY = datetime.now(ZoneInfo("Asia/Taipei")).date()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def emit(tag, value):
    print(f"PREVIEW {tag} " + json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def name(row):
    return row.get("display_name") or row.get("name_en")


def versions(row):
    return [p["code"] for p in row.get("platforms", []) if p.get("code") in ("NS", "NS2")]


def facts(row, code):
    """One NS/NS2 version's matching facts in a master row."""
    store = row.get(official_store.FIELD) or {}
    product = ((store.get(code) or {}).get("product")) or {}
    japan = (((row.get(nintendo_japan.FIELD) or {}).get(code) or {}).get("product")) or {}
    release = next((r for r in row.get("releases") or [] if r.get("platform") == code), None) or {}
    return {"hk": product.get("nsuid"), "basis": product.get("matched_by"), "jp": japan.get("nsuid"),
            "url": (row.get("platform_urls") or {}).get(code),
            "day": release.get("date"), "region": release.get("region")}


stored = decode_master(load(STORED))["games"]
passes = []
for directory in PASSES:
    master = decode_master(load(f"{directory}/nintendo_master.json"))
    public = load(f"{directory}/nintendo_upcoming.json")
    status = load(f"{directory}/nintendo_refresh_status.json")
    passes.append((directory, master, public, status))
    for key in ("nintendo_apps", "nintendo_japan", "nintendo_codes", "nintendo_official", "store_pages"):
        emit(f"{directory} receipt {key}", status.get(key))
    try:
        validate_bundle(dict(zip(FILES, (master, public, status))),
                        now=datetime.fromisoformat(master["generated_at"].replace("Z", "+00:00")) + timedelta(minutes=5))
        emit(f"{directory} publisher_gate", "ok")
    except Exception as error:  # noqa: BLE001 - a preview reports any failure
        emit(f"{directory} publisher_gate", repr(error))

directory, master, public, status = passes[-1]
after = master["games"]
shown = {row["id"]: row for row in public["games"] + public.get("undated_games", [])}
changed, bases = [], {}
for key, row in sorted(shown.items(), key=lambda item: name(item[1]) or ""):
    for code in versions(row):
        new, old = facts(after[key], code), facts(stored.get(key) or {}, code)
        bases[(code, new["basis"] if new["hk"] else "none")] = bases.get((code, new["basis"] if new["hk"] else "none"), 0) + 1
        if new != old:
            changed.append({"game": name(row), "id": key, "platform": code, "before": old, "after": new})
emit("bases", {f"{code} {basis}": count for (code, basis), count in sorted(bases.items(), key=str)})
emit("changed_count", len(changed))
for entry in changed:
    emit("changed", entry)


def find_product(nsuid, field):
    """[(game, platform, facts)] for the versions whose product (hk or jp) is nsuid, before and after."""
    result = []
    for label, games in (("before", stored), ("after", after)):
        for key, row in games.items():
            for code in ("NS", "NS2"):
                if facts(row, code)[field] == nsuid:
                    result.append({"when": label, "game": name(row), "id": key, "platform": code, **facts(row, code)})
    return result


for nsuid, field, note in (("70010000131073", "hk", "掘地求財：土給得 NS2: TW 12/04, HK link"),
                           ("70010000115468", "hk", "鏈獸角鬥 NS: HK link"),
                           ("70010000133319", "jp", "Hello, Luigi! NS: Japan product"),
                           ("70010000133322", "jp", "Hello, Peach! NS: Japan product"),
                           ("70010000135062", "hk", "皮克敏4 Switch 2 Edition stays"),
                           ("70010000122705", "hk", "異度神劍3 Switch 2 Edition stays"),
                           ("70010000116134", "hk", "The Séance of Blake Manor NS2: TW search link"),
                           ("70010000122851", "hk", "深巖銀河：倖存者 NS: TW search link"),
                           ("70010000138856", "hk", "深巖銀河：倖存者 NS2: TW search link")):
    emit("case", {"note": note, "nsuid": nsuid, "rows": find_product(nsuid, field)})
# Call of Duty: Modern Warfare 4's Switch 2 page leads to the free Call of Duty app, no longer
# sold in Hong Kong (70010000103440): not used, the US page stays.
emit("case", {"note": "Call of Duty MW4 NS2: not the ended app", "nsuid": "70010000103440",
              "rows": find_product("70010000103440", "hk"),
              "versions": {label: facts(games["igdb:403310"], "NS2") for label, games in (("before", stored),
                                                                                        ("after", after))
                           if "igdb:403310" in games}})

# The bound products Hong Kong's eShop does not sell (their page answered 404).
for key, row in sorted(after.items()):
    pages = (row.get(nintendo_apps.FIELD) or {}).get("pages") or {}
    for code in ("NS", "NS2"):
        product = ((row.get(official_store.FIELD) or {}).get(code) or {}).get("product") or {}
        if product and (pages.get(product["nsuid"]) or {}).get("sold") is False:
            emit("not_sold_in_hong_kong", {"game": name(row), "id": key, "platform": code, "nsuid": product["nsuid"],
                                           "shown": key in shown, "url": facts(row, code)["url"]})

# The seven Asian versions: their product unchanged, and their software codes
# (the US page's, Nintendo Taiwan's) by the first four characters.
search = NintendoTaiwanSearchClient().fetch()
taiwan_codes = {}
for entry in search.get("entries") or []:
    if entry.get("nsuid") and entry.get("code"):
        taiwan_codes.setdefault(entry["nsuid"], set()).add(entry["code"])
emit("taiwan_search", {"status": search.get("status"), "products_with_codes": len(taiwan_codes)})
for word in ("地球防衛軍5", "塊魂", "RESONANCE", "Remothered", "異界揭蹤", "慟哭幽光", "煤炭鎮"):
    for key, row in after.items():
        for code in ("NS", "NS2"):
            product = ((row.get(official_store.FIELD) or {}).get(code) or {}).get("product") or {}
            if not any(word.lower() in title.lower() for title in product.get("titles") or []):
                continue
            us = nintendo_codes.version_codes(row.get(nintendo_codes.FIELD)).get(code, set())
            apps = nintendo_codes.version_applications(row.get(nintendo_codes.FIELD)).get(code, [])
            tw = taiwan_codes.get(product["nsuid"], set())
            emit("asian_version", {"word": word, "game": name(row), "id": key, "platform": code,
                                   "before": facts(stored.get(key) or {}, code)["hk"], "after": product["nsuid"],
                                   "basis": product.get("matched_by"), "us_codes": sorted(us), "taiwan_codes": sorted(tw),
                                   "same_software": bool({c[:4] for c in us} & {c[:4] for c in tw}),
                                   "program_ids": apps,
                                   "hk_answers": {a: (((row.get(nintendo_apps.FIELD) or {}).get("apps") or {}).get(a) or {})
                                                  for a in apps}})

# The versions the month deadline stops from the day after SINCE: no Taiwan or
# Hong Kong product, their day on the game page over SEARCH_DAYS behind.
later = max(TODAY, nintendo_apps.SINCE) + timedelta(days=1)
stopping = []
for key, row in shown.items():
    for code in versions(row):
        if facts(after[key], code)["hk"]:
            continue
        day = next((date.fromisoformat(r["date"]) for r in (row.get("releases") or []) + (row.get("earlier_releases") or [])
                    if r.get("platform") == code), None)
        if not nintendo_apps.searching(day, later):
            stopping.append({"game": name(row), "id": key, "platform": code, "day": day.isoformat(),
                             "url": facts(after[key], code)["url"]})
emit("stopping_from", {"day": later.isoformat(), "count": len(stopping)})
for entry in sorted(stopping, key=lambda entry: entry["day"]):
    emit("stopping", entry)
