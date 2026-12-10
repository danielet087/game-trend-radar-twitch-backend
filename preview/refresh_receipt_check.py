"""Read-only (2026-12-10): today's console receipt and a few console rows from the database.

Reads the site's source in the database (no hydrate, nothing written): the
08:30 run's nintendo_refresh_status.json (Japan matches, release times, store
pages) and, from nintendo_upcoming.json, the nine versions matched to Japan's
eShop by code on 12-09 plus Wish Upon A Llama's store fields.
"""
import json

from radar_core.storage import primary

SOURCE = "danielet087/game-trend-radar@main"
STATUS, UPCOMING = "data/nintendo_refresh_status.json", "data/nintendo_upcoming.json"
WANT = {"igdb:414245", "igdb:378225", "igdb:347825", "igdb:408719", "igdb:381235",
        "igdb:417178", "igdb:348210", "igdb:417167", "igdb:416122", "igdb:258962"}

head, files = primary.read_files(SOURCE, [STATUS, UPCOMING])
print("HEAD", json.dumps({key: head.get(key) for key in ("generation", "manifest_digest")}), flush=True)
status = json.loads(files[STATUS].decode("utf-8"))
print("STATUS keys", sorted(status), flush=True)
for key in ("generated_at", "nintendo_japan", "release_times", "store_pages", "nintendo_codes"):
    print("STATUS", key, json.dumps(status.get(key), ensure_ascii=False)[:2500], flush=True)
upcoming = json.loads(files[UPCOMING].decode("utf-8"))
print("UPCOMING generated_at", upcoming.get("generated_at"), "games", len(upcoming.get("games") or []), flush=True)
for game in upcoming.get("games") or []:
    if game.get("id") not in WANT:
        continue
    rows = []
    for row in game.get("releases") or []:
        if row.get("platform") not in ("NS", "NS2", "PS5"):
            continue
        rows.append({key: value for key, value in row.items() if value not in (None, False, "", [])
                     and (key in ("platform", "date", "region", "source", "japan_date", "timezone_status")
                          or "store" in key or "eshop" in key or "url" in key or "label" in key)})
    extra = {key: value for key, value in game.items() if ("store" in key or "eshop" in key) and value}
    print("GAME", game["id"], game.get("display_name") or game.get("name_en"),
          json.dumps(rows, ensure_ascii=False)[:1500], json.dumps(extra, ensure_ascii=False)[:800], flush=True)
