"""Read-only (2026-12-22): what igdb-backend #56 and claude/launch-records change on the site.

argv: main's collection output, then the branches'. Prints PREVIEW lines: the
publisher's gate, the receipts, and each public console version whose days,
undated mark or price differ.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from nintendo_backend.persistence import decode_master
from scripts.publish import FILES, validate_bundle


def load(directory):
    read = lambda name: json.loads((Path(directory) / name).read_text(encoding="utf-8"))
    return decode_master(read("nintendo_master.json")), read("nintendo_upcoming.json"), read("nintendo_refresh_status.json")


def emit(tag, value):
    print(f"PREVIEW {tag} " + json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def games(public):
    return {row["id"]: row for row in public["games"] + public.get("undated_games", [])}


def rest(row):
    """A row without its days and prices, to show any other change."""
    skip = {"releases", "earlier_releases", "undated_releases", "platform_prices"}
    return {key: value for key, value in row.items() if key not in skip}


def days(row):
    pick = lambda field: sorted([[r.get("platform"), r.get("date"), r.get("region"), r.get("japan_date")] for r in row.get(field) or []
                                 if isinstance(r, dict)], key=str) if isinstance(row.get(field), list) else row.get(field)
    return {field: pick(field) for field in ("releases", "earlier_releases")} | {"undated": row.get("undated_releases")}


(_, before, _), (master, after, status) = load(sys.argv[1]), load(sys.argv[2])
try:
    validate_bundle(dict(zip(FILES, (master, after, status))),
                    now=datetime.fromisoformat(master["generated_at"].replace("Z", "+00:00")) + timedelta(minutes=5))
    emit("publisher_gate", "ok")
except Exception as error:  # noqa: BLE001 - a preview reports any failure
    emit("publisher_gate", repr(error))
emit("counts", {"before": [len(before["games"]), len(before.get("undated_games", []))],
                "after": [len(after["games"]), len(after.get("undated_games", []))]})
emit("nintendo_official", status.get("nintendo_official"))
emit("igdb_date_statuses", status.get("igdb_date_statuses"))
old, new = games(before), games(after)
for key in sorted(old.keys() ^ new.keys()):
    row = old.get(key) or new[key]
    emit("only_" + ("before" if key in old else "after"), {"id": key, "name": row.get("display_name"), **days(row)})
currencies = {}
for key in sorted(old.keys() & new.keys()):
    a, b = old[key], new[key]
    if days(a) != days(b):
        emit("days", {"id": key, "name": b.get("display_name"), "before": days(a), "after": days(b)})
    changed = sorted(field for field in rest(a).keys() | rest(b).keys() if a.get(field) != b.get(field))
    if changed:
        emit("other", {"id": key, "name": b.get("display_name"),
                       "fields": {field: [str(a.get(field))[:160], str(b.get(field))[:160]] for field in changed}})
    for code in ("NS", "NS2", "PS5"):
        was, now = (a.get("platform_prices") or {}).get(code), (b.get("platform_prices") or {}).get(code)
        pair = f'{code} {(was or {}).get("currency")}>{(now or {}).get("currency")}'
        if was or now:
            currencies[pair] = currencies.get(pair, 0) + 1
        if (was or {}).get("currency") != (now or {}).get("currency") or (now or {}).get("currency") == "HKD":
            show = lambda price: price and [price["currency"], price["final_cents"] / 100, price.get("discount_pct")]
            emit("price", {"id": key, "name": b.get("display_name"), "platform": code, "before": show(was), "after": show(now)})
emit("currencies", currencies)

for key, row in sorted(new.items()):
    if row.get("platform_on_sale"):
        emit("on_sale", {"id": key, "name": row.get("display_name"), "on_sale": row["platform_on_sale"], **days(row)})
emit("launch_times", status.get("nintendo_launch_times"))
# The Taiwan price service's own answer for each version still priced in HK$.
import time  # noqa: E402

import requests  # noqa: E402

for country in ("TW", "HK"):
    ids = sorted({price["source_url"].rsplit("/", 1)[-1] for row in new.values()
                  for price in (row.get("platform_prices") or {}).values() if price["currency"] == "HKD"})
    reply = requests.get("https://api.ec.nintendo.com/v1/price", timeout=20,
                         params={"country": country, "lang": "zh", "ids": ",".join(ids[:50])})
    for item in reply.json().get("prices", []):
        emit("raw_" + country, item)
    time.sleep(1)
