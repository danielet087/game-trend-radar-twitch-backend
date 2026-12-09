"""Rebuild the console list from the stored ledger with this checkout's code: no
network, nothing written back. Writes output/nintendo_upcoming.json and
output/lists.json (the NS/NS2 versions kept as before, and the 08:30 receipt)."""
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from nintendo_backend import nintendo_codes, nintendo_japan
from nintendo_backend.catalog import build_documents, release_time_summary
from nintendo_backend.chinese_names import load_registry
from nintendo_backend.languages import load_combined_registry as load_language_registry
from nintendo_backend.persistence import decode_master
from nintendo_backend.taiwan_releases import load_combined_registry as load_release_registry
from scripts.publish import (CHINESE_NAME_REGISTRY, NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY,
                             PLAYSTATION_RELEASE_REGISTRY, TAIWAN_RELEASE_REGISTRY)

master = decode_master(json.loads(Path("input/nintendo_master.json").read_text(encoding="utf-8")))
now = datetime.now(timezone.utc).replace(microsecond=0)
checked_at = now.isoformat().replace("+00:00", "Z")
start = now.astimezone(ZoneInfo("Asia/Taipei")).date()
rows = master["games"]
retained = sorted(row["igdb_id"] for row in rows.values() if not isinstance(row.get("raw"), dict))
built, catalog, _ = build_documents(
    [row["raw"] for row in rows.values() if isinstance(row.get("raw"), dict)], start=start, checked_at=checked_at,
    previous=master, source=master["source"], name_registry=load_registry(CHINESE_NAME_REGISTRY),
    release_registry=load_release_registry(TAIWAN_RELEASE_REGISTRY, PLAYSTATION_RELEASE_REGISTRY),
    language_registry=load_language_registry(NINTENDO_LANGUAGE_REGISTRY, PLAYSTATION_LANGUAGE_REGISTRY),
    retained_unavailable_ids=retained)
Path("output").mkdir(exist_ok=True)
Path("output/nintendo_upcoming.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")

OFFICIAL = {"taiwan_official_date": "台灣官網", "hong_kong_official_date": "香港官網"}
gap, no_japan, surprises = [], [], []
for row in catalog["games"] + catalog.get("undated_games", []):
    stored = built["games"].get(row["id"]) or {}
    japan = stored.get(nintendo_japan.FIELD)
    us_pages = nintendo_codes.store_links(stored.get(nintendo_codes.FIELD))
    name = row.get("display_name") or row.get("name_zh_tw") or row.get("name_en")
    marked = [(release, False) for release in row.get("releases") or []]
    marked += [(release, True) for release in row.get("earlier_releases") or []]
    for release, released in marked:
        code = release.get("platform")
        if code not in nintendo_japan.PLATFORMS:
            continue
        product, _ = nintendo_japan.current(japan, code, checked_at)
        status = release.get("timezone_status")
        entry = {"id": row["id"], "name": name, "platform": code, "date": release.get("date"), "released": released}
        if status in OFFICIAL:
            if product and not release.get("japan_date"):
                gap.append({**entry, "source": OFFICIAL[status], "japan_date": product.get("date")})
            elif not product:
                no_japan.append({**entry, "source": OFFICIAL[status], "us_eshop": us_pages.get(code, "")})
        elif release.get("source") == "IGDB":
            item = {**entry, "source": "IGDB", "igdb_region": release.get("region"), "us_eshop": us_pages.get(code, "")}
            (surprises if product else no_japan).append(item)
lists = {"checked_at": checked_at, "start": start.isoformat(), "retained": retained,
         "listed": len(catalog["games"]), "page_only": len(catalog.get("undated_games", [])),
         "receipt": release_time_summary(catalog["games"]), "gap_kept": gap, "no_japan_kept": no_japan,
         "igdb_with_japan_product": surprises}
Path("output/lists.json").write_text(json.dumps(lists, ensure_ascii=False), encoding="utf-8")
