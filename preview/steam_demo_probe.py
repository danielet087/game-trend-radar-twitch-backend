"""Read-only: what Steam says about the queue's undated games and their demos (2026-12-09).

Prints one JSON line per request: Store Browse (TW, english and tchinese) with
release, basic info and related items; appdetails (cc=TW, l=tchinese) release
date, demos and type; and each listed demo's own Store Browse release.
"""
import json
import sys
import time

import requests

BROWSE = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
DETAILS = "https://store.steampowered.com/api/appdetails"
APPS = [int(x) for x in sys.argv[1].split(",")]
session = requests.Session()
session.headers["User-Agent"] = "GameTrendRadarPreview/1.0"


def browse(ids, language):
    payload = {"ids": [{"appid": i} for i in ids],
               "context": {"country_code": "TW", "language": language, "steam_realm": 1},
               "data_request": {"include_release": True, "include_basic_info": True}}
    time.sleep(1.5)
    response = session.get(BROWSE, params={"input_json": json.dumps(payload)}, timeout=25)
    return response.status_code, (response.json().get("response") or {}).get("store_items") or []


def show(kind, **fields):
    print("PROBE", json.dumps({"kind": kind, **fields}, ensure_ascii=False), flush=True)


demos = set()
for language in ("english", "tchinese"):
    status, items = browse(APPS, language)
    for item in items:
        related = item.get("related_items") or {}
        demos.update(x for x in related.get("demo_appid") or [] if isinstance(x, int))
        show("browse", language=language, http=status, appid=item.get("appid"), name=item.get("name"),
             success=item.get("success"), visible=item.get("visible"), type=item.get("type"),
             is_coming_soon=item.get("is_coming_soon"), release=item.get("release"), related_items=related)
for appid in APPS:
    time.sleep(1.5)
    response = session.get(DETAILS, params={"appids": appid, "cc": "TW", "l": "tchinese"}, timeout=25)
    envelope = (response.json() or {}).get(str(appid)) or {}
    data = envelope.get("data") or {}
    show("appdetails", http=response.status_code, appid=appid, success=envelope.get("success"),
         type=data.get("type"), name=data.get("name"), release_date=data.get("release_date"),
         demos=data.get("demos"), is_free=data.get("is_free"))
if demos:
    status, items = browse(sorted(demos), "english")
    for item in items:
        stamp = (item.get("release") or {}).get("steam_release_date")
        show("demo", http=status, appid=item.get("appid"), name=item.get("name"), type=item.get("type"),
             is_coming_soon=item.get("is_coming_soon"), release=item.get("release"),
             released_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(stamp))) if stamp else None,
             related_items=item.get("related_items"))
