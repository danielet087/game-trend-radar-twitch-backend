"""Read-only exploration (2026-12-10, ticket 任天堂港日eShop程式ID對應).

For a few NS/NS2 games in the stored ledger: the US eShop page's product fields
(the program ID), where Nintendo's /apps/<program ID>/HK and /JP links lead
(each hop), what the Hong Kong eShop shows for products it does not sell, and
whether Nintendo Japan's search can find a product by its eShop ID. Prints JSON
lines; nothing is written back.
"""
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

from nintendo_backend import nintendo_codes
from nintendo_backend.persistence import decode_master

master = decode_master(json.loads(Path("input/nintendo_master.json").read_text(encoding="utf-8")))
session = requests.Session()
session.trust_env = False
NEXT = re.compile(r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', re.S)
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S)


def show(kind, **fields):
    print(kind, json.dumps(fields, ensure_ascii=False), flush=True)


def get(url, **options):
    time.sleep(1.0)
    try:
        return session.get(url, timeout=20, allow_redirects=False, **options)
    except requests.RequestException as error:
        return error


def chain(url, hops=6):
    steps = []
    for _ in range(hops):
        response = get(url)
        if isinstance(response, Exception):
            steps.append({"url": url, "error": type(response).__name__})
            break
        location = response.headers.get("Location")
        step = {"url": url, "status": response.status_code, "location": location}
        steps.append(step)
        if response.status_code in (301, 302, 303, 307, 308) and location:
            url = urljoin(url, location)
            continue
        text = response.text if response.status_code == 200 and len(response.content) < 3_000_000 else ""
        title = TITLE.search(text)
        step.update(title=" ".join(title[1].split())[:160] if title else None,
                    not_found_zh="找不到指定的頁面" in text, bytes=len(response.content))
        break
    return steps


def product_fields(url):
    response = get(url)
    if isinstance(response, Exception) or response.status_code != 200:
        return {"status": getattr(response, "status_code", type(response).__name__)}
    found = NEXT.search(response.text)
    if not found:
        return {"status": "no_next_data"}
    state = json.loads(found[1])["props"]["pageProps"].get("initialApolloState") or {}
    key = url.rstrip("/").rsplit("/", 1)[-1]
    rows = []
    for value in state.values():
        if isinstance(value, dict) and value.get("__typename") == "Product":
            rows.append({"own": value.get("urlKey") == key,
                         **{name: field for name, field in value.items()
                            if isinstance(field, (str, int, bool)) and len(str(field)) <= 80
                            and name not in {"__typename", "description"}}})
    return {"status": 200, "products": rows[:6]}


rows = master["games"]
wanted_nsuids = {"70010000135062", "70010000122705", "70010000116134", "70010000122851", "70010000138856"}
wanted_names = ("hello, luigi", "hello, peach", "chained beasts", "deep rock galactic: survivor", "séance of blake manor",
                "katamari", "earth defense force 5", "final fantasy resonance", "remothered: red nun", "anomalith",
                "crayon shin-chan", "pikmin 4", "xenoblade chronicles 3")
picked = []
for key, row in rows.items():
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else None
    if not raw:
        continue
    store = row.get("official_store") or {}
    nsuids = {(store.get(code) or {}).get("product", {}).get("nsuid") for code in ("NS", "NS2")
              if isinstance(store.get(code), dict) and store[code].get("product")}
    name = (raw.get("name") or "").lower()
    if nsuids & wanted_nsuids or any(part in name for part in wanted_names):
        picked.append((key, raw, store))
show("PICKED", count=len(picked), names=[raw["name"] for _, raw, _ in picked])
seen_ids = []
for key, raw, store in picked[:16]:
    links = nintendo_codes.links(raw)
    bound = {code: (store.get(code) or {}).get("product", {}).get("nsuid") for code in ("NS", "NS2")
             if isinstance(store.get(code), dict) and store[code].get("product")}
    show("GAME", key=key, name=raw["name"], links=links, bound=bound)
    for url in links[:2]:
        fields = product_fields(url)
        show("US_PAGE", key=key, url=url, **fields)
        for product in fields.get("products") or []:
            app = product.get("applicationId")
            if product.get("own") and isinstance(app, str) and app not in seen_ids:
                seen_ids.append(app)
                for region in ("HK", "JP"):
                    show("APP", key=key, application_id=app, region=region,
                         steps=chain(f"https://ec.nintendo.com/apps/{app}/{region}"))
for nsuid in sorted(wanted_nsuids):
    show("HK_TITLE", nsuid=nsuid, steps=chain(f"https://ec.nintendo.com/HK/zh/titles/{nsuid}"))
for params in ({"fq": "nsuid:70010000133319"}, {"fq": "nsuid_s:70010000133319"}, {"fq": "id:70010000133319"},
               {"q": "70010000133319"}):
    response = get("https://search.nintendo.jp/nintendo_soft/search.json", params={**params, "limit": 5})
    if isinstance(response, Exception):
        show("JP_SEARCH", params=params, error=type(response).__name__)
        continue
    try:
        document = response.json()
    except ValueError:
        document = None
    items = ((document or {}).get("result") or {}).get("items") or []
    show("JP_SEARCH", params=params, status=response.status_code, total=((document or {}).get("result") or {}).get("total"),
         items=[{name: item.get(name) for name in ("nsuid", "icode", "title", "hard", "sform", "sdate", "id")} for item in items[:3]],
         keys=sorted(items[0])[:60] if items else None)
