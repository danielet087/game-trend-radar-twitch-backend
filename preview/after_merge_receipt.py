"""Read-only (2026-12-11): the console receipt after igdb-backend#55's manual collection.

Reads the site's source in the database (nothing written): the receipt's
program ID lookups (nintendo_apps), Japan lookups, US pages, store pages and
release times, and the console rows of a few versions #55 changes.
"""
import json
import re

from radar_core.storage import primary

SOURCE = "danielet087/game-trend-radar@main"
STATUS, UPCOMING = "data/nintendo_refresh_status.json", "data/nintendo_upcoming.json"
WANT = {"chained": r"chained beasts|鏈獸|鎖鏈獸", "seance": r"s[ée]ance of blake manor",
        "drg": r"deep rock galactic|深巖銀河", "cod": r"modern warfare 4|現代戰爭\s*4",
        "llama": r"wish upon a llama", "dig": r"掘地求財|土給得"}

head, files = primary.read_files(SOURCE, [STATUS, UPCOMING])
print("HEAD", json.dumps({key: head.get(key) for key in ("generation", "manifest_digest")}), flush=True)
status = json.loads(files[STATUS].decode("utf-8"))
for key in ("generated_at", "trigger_source", "run_id", "nintendo_apps", "nintendo_japan", "nintendo_codes",
            "store_pages", "release_times", "nintendo_languages"):
    print("STATUS", key, json.dumps(status.get(key), ensure_ascii=False)[:3000], flush=True)
upcoming = json.loads(files[UPCOMING].decode("utf-8"))
games = (upcoming.get("games") or []) + (upcoming.get("undated_games") or [])
print("UPCOMING generated_at", upcoming.get("generated_at"), "games", len(games), flush=True)
for game in games:
    text = " | ".join(str(value) for key, value in game.items() if "name" in key and isinstance(value, str))
    for tag, pattern in WANT.items():
        if not re.search(pattern, text, re.I):
            continue
        rows = [{key: value for key, value in row.items() if value not in (None, False, "", [])
                 and (key in ("platform", "date", "region", "source", "japan_date")
                      or "store" in key or "eshop" in key or "url" in key or "label" in key or "match" in key)}
                for row in game.get("releases") or [] if row.get("platform") in ("NS", "NS2", "PS5")]
        extra = {key: value for key, value in game.items()
                 if ("store" in key or "eshop" in key or "url" in key or "app" in key) and value}
        print("GAME", tag, game.get("id"), text[:120], json.dumps(rows, ensure_ascii=False)[:1500],
              json.dumps(extra, ensure_ascii=False)[:1200], flush=True)
