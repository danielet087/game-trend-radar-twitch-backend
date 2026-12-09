"""Before merging igdb-backend japan-eshop-code-search (2026-12-09): which NS/NS2
versions Nintendo Japan's eShop would now find, read-only.

Loads the stored ledger; for every listed game with an NS/NS2 version that has
no Japan eShop product (its day upcoming, within the last year, or none), reads
Nintendo Taiwan's site data once (for its products' software codes), then looks
the game up on Nintendo Japan's search with main's lookup and with the branch's,
on the same replies (each request made once). Writes output/before.json and
output/after.json (the console list without and with the branch's finds, built
with the same code), and output/lookups.json (each version: what main and the
branch find, and what the searches returned on its hardware). Nothing is
written back.
"""
import difflib
import importlib.util
import json
import sys
import time
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from nintendo_backend import nintendo_codes, nintendo_japan, nintendo_official, nintendo_taiwan, official_store
from nintendo_backend import nintendo_taiwan_search
from nintendo_backend.catalog import build_documents
from nintendo_backend.chinese_names import load_registry
from nintendo_backend.languages import load_combined_registry as load_language_registry
from nintendo_backend.persistence import decode_master
from nintendo_backend.taiwan_releases import load_combined_registry as load_release_registry
from scripts.publish import (CHINESE_NAME_REGISTRY, NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY,
                             PLAYSTATION_RELEASE_REGISTRY, TAIWAN_RELEASE_REGISTRY)

MAIN_MODULE = sys.argv[1]  # main's nintendo_backend/nintendo_japan.py
BUDGET = int(sys.argv[2]) if len(sys.argv) > 2 else 450
spec = importlib.util.spec_from_file_location("nintendo_backend.nintendo_japan_main", MAIN_MODULE)
main_japan = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = main_japan
spec.loader.exec_module(main_japan)

master = decode_master(json.loads(Path("input/nintendo_master.json").read_text(encoding="utf-8")))
now = datetime.now(timezone.utc).replace(microsecond=0)
checked_at = now.isoformat().replace("+00:00", "Z")
today = now.astimezone(ZoneInfo("Asia/Taipei")).date()
registries = dict(name_registry=load_registry(CHINESE_NAME_REGISTRY),
                  release_registry=load_release_registry(TAIWAN_RELEASE_REGISTRY, PLAYSTATION_RELEASE_REGISTRY),
                  language_registry=load_language_registry(NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY))


def build(ledger):
    rows = ledger["games"]
    retained = sorted(row["igdb_id"] for row in rows.values() if not isinstance(row.get("raw"), dict))
    return build_documents([row["raw"] for row in rows.values() if isinstance(row.get("raw"), dict)], start=today,
                           checked_at=checked_at, previous=ledger, source=ledger["source"],
                           retained_unavailable_ids=retained, **registries)


built, catalog, _ = build(master)
Path("output").mkdir(exist_ok=True)
Path("output/before.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")


class Recording:
    """Nintendo Japan's search as the branch's client asks it, each request once, replies kept."""
    def __init__(self, budget):
        self.session = requests.Session()
        self.session.trust_env = False
        self.budget, self.request_count, self.stopped, self.docs = budget, 0, None, {}

    def _get(self, params):
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        if key not in self.docs:
            if self.stopped or self.request_count >= self.budget:
                return {"status": self.stopped or "budget_exhausted", "products": None}
            if self.request_count:
                time.sleep(1.0)
            self.request_count += 1
            try:
                response = self.session.get(nintendo_japan.SEARCH_URL, params=params, timeout=15, allow_redirects=False)
                if response.status_code == 429:
                    self.stopped = "rate_limited"
                    return {"status": "rate_limited", "products": None}
                self.docs[key] = response.json() if response.status_code == 200 else None
            except (requests.RequestException, ValueError):
                self.docs[key] = None
        products = nintendo_japan.parse_results(self.docs[key])
        return {"status": "ok", "products": products} if products is not None else {"status": "unavailable", "products": None}

    def search(self, name):
        return self._get({"q": name, "limit": nintendo_japan.RESULT_LIMIT})

    def search_code(self, software):
        if not isinstance(software, str) or not nintendo_japan._SOFTWARE.fullmatch(software):
            return {"status": "unavailable", "products": None}
        return self._get({"fq": f"icode_s:{software}*", "limit": nintendo_japan.RESULT_LIMIT})

    def items(self, params_list):
        for params in params_list:
            document = self.docs.get(json.dumps(params, sort_keys=True, ensure_ascii=False)) or {}
            for item in ((document.get("result") or {}).get("items") or []):
                if isinstance(item, dict):
                    yield params, item


# Nintendo Taiwan's site data: every product's software code.
taiwan = nintendo_taiwan_search.NintendoTaiwanSearchClient().fetch()
rows = nintendo_official.products({nintendo_taiwan_search.SEARCH_URL: taiwan["entries"]}) if taiwan["status"] == "ok" else []
taiwan_codes = {(row["platform"], row["nsuid"]): set(row["codes"]) for row in rows if row["nsuid"] and row["codes"]}


def version_codes(stored):
    result = nintendo_codes.version_codes(stored.get(nintendo_codes.FIELD))
    for platform, product in official_store.nintendo_products(stored.get(official_store.FIELD)):
        result.setdefault(platform, set()).update(taiwan_codes.get((platform, product["nsuid"]), ()))
    return {platform: values for platform, values in result.items() if values}


def similar(title, names):
    key = nintendo_taiwan.normalize(title)
    best = 0.0
    for name in names:
        if len(name) >= 4 and key and (name in key or key in name):
            best = max(best, 0.9)
        best = max(best, difflib.SequenceMatcher(None, key, name).ratio() if key and name else 0.0)
    return round(best, 2)


def brief(product):
    return {key: product.get(key) for key in ("title", "date", "nsuid", "code")} if product else None


client = Recording(BUDGET)
targets = []
for turn, public_rows in enumerate((catalog["games"], catalog.get("undated_games", []))):
    for public in public_rows:
        stored = master["games"].get(public["id"]) or {}
        raw = stored.get("raw")
        versions = [p["code"] for p in public["platforms"] if p["code"] in nintendo_japan.PLATFORMS]
        if not isinstance(raw, dict) or not versions:
            continue
        japan = built["games"].get(public["id"], {}).get(nintendo_japan.FIELD)
        missing = [code for code in versions if not nintendo_japan.current(japan, code, checked_at)[0]]
        shown = sorted(date.fromisoformat(r["date"]) for r in public["releases"] if r["platform"] in versions)
        upcoming = [day for day in shown if day >= today]
        release = upcoming[0] if upcoming else (shown[-1] if shown else None)
        if missing and (release is None or release >= today - timedelta(days=nintendo_japan.OLDEST_DAYS)):
            targets.append(((release is None, not upcoming, abs((release - today).days) if release else 0, public["id"]),
                            turn, public, stored, raw, versions, missing, japan))

after_master = deepcopy(master)
lookups = []
for _, turn, public, stored, raw, versions, missing, japan in sorted(targets, key=lambda item: item[0]):
    igdb_days = {}
    for code in versions:
        release = next((r for r in public["releases"] if r["platform"] == code), None)
        official = release and release["source"] == "official_registry" and release.get("source_date")
        day = (release["source_date"] if official else release["date"]) if release else None
        igdb_days[code] = date.fromisoformat(day) if day else None
    software = nintendo_codes.codes(stored.get(nintendo_codes.FIELD))
    own = version_codes(stored)
    old = main_japan.lookup(client, raw, stored, igdb_days, today, software)
    new = nintendo_japan.lookup(client, raw, stored, igdb_days, today, software, own)
    names = nintendo_taiwan.game_keys(raw, stored)
    merged = nintendo_japan.merge(japan, raw, new, checked_at, tracked=tuple(versions))
    if merged is not None:
        after_master["games"][public["id"]][nintendo_japan.FIELD] = merged
    queries = [{"q": name, "limit": nintendo_japan.RESULT_LIMIT} for name in nintendo_japan.queries(raw)]
    queries += [{"fq": f"icode_s:{prefix}*", "limit": nintendo_japan.RESULT_LIMIT}
                for prefix in sorted({code[:4] for values in own.values() for code in values})]
    for code in versions:
        on_hardware = []
        for params, item in client.items(queries):
            if nintendo_japan.HARDWARE.get(item.get("hard")) != code:
                continue
            product = nintendo_japan.parse_item(item)
            on_hardware.append({"title": item.get("title"), "sform": item.get("sform"), "sctg": item.get("sctg"),
                                "sdate": item.get("sdate"), "icode": item.get("icode"), "ssitu": item.get("ssitu"),
                                "full_game": product is not None, "similar": similar(item.get("title") or "", names),
                                "same_code": bool(item.get("icode")) and any(str(item["icode"])[:4] == c[:4] for c in own.get(code, ())),
                                "via": params.get("q") or params.get("fq")})
        on_hardware.sort(key=lambda row: (-row["same_code"], -row["similar"]))
        lookups.append({
            "id": public["id"], "name": public.get("display_name") or public.get("name_zh_tw") or public.get("name_en"),
            "name_en": raw.get("name"), "platform": code, "turn": turn, "missing": code in missing,
            "release": next(({"date": r["date"], "source": r["source"], "region": r.get("region")}
                             for r in public["releases"] if r["platform"] == code), None),
            "igdb_day": igdb_days[code].isoformat() if igdb_days[code] else None,
            "stored": brief(nintendo_japan.current(japan, code, checked_at)[0]),
            "checked_at": (japan or {}).get("checked_at"),
            "main": brief(old["found"].get(code)), "main_status": old["status"],
            "branch": brief(new["found"].get(code)), "branch_status": new["status"], "by_code": code in new["by_code"],
            "codes": sorted(own.get(code, ())), "us_codes": sorted(software),
            "queries": nintendo_japan.queries(raw), "hardware_items": len(on_hardware), "near": on_hardware[:5]})

_, after, _ = build(after_master)
Path("output/after.json").write_text(json.dumps(after, ensure_ascii=False), encoding="utf-8")
Path("output/lookups.json").write_text(json.dumps({"checked_at": checked_at, "today": today.isoformat(),
                                                   "taiwan": taiwan["status"], "taiwan_codes": len(taiwan_codes),
                                                   "requests": client.request_count, "stopped": client.stopped,
                                                   "games": len(targets), "versions": lookups}, ensure_ascii=False),
                                       encoding="utf-8")
print(f"PREVIEW_DONE games={len(targets)} requests={client.request_count} stopped={client.stopped} taiwan={taiwan['status']}")
