"""Read-only (2026-12-11): today's console receipt and Japan lookups from the database.

Reads the site's source and the IGDB ledger in the database (no hydrate,
nothing written): the 08:30 run's nintendo_refresh_status.json (Japan lookups,
release times, store pages), and from the ledger the games whose Japan lookup
was attempted in that run, with the ones the request budget stopped part-way.
"""
import base64
import gzip
import json

from radar_core.storage import primary

SOURCE = "danielet087/game-trend-radar@main"
LEDGER_REPO, LEDGER_BRANCH = "danielet087/game-trend-radar-igdb-backend", "nintendo-state"
STATUS, MASTER = "data/nintendo_refresh_status.json", "data/nintendo_master.json"

head, files = primary.read_files(SOURCE, [STATUS, MASTER])
print("HEAD", json.dumps({key: head.get(key) for key in ("generation", "manifest_digest")}), flush=True)
status = json.loads(files[STATUS].decode("utf-8"))
print("STATUS keys", sorted(status), flush=True)
for key in ("generated_at", "nintendo_japan", "release_times", "nintendo_codes", "store_pages"):
    print("STATUS", key, json.dumps(status.get(key), ensure_ascii=False)[:2500], flush=True)

raw = files.get(MASTER)
where = "frontend"
if raw is None:
    ledger_head, ledger = primary.read_files(LEDGER_REPO, [MASTER], branch=LEDGER_BRANCH)
    raw, where = ledger[MASTER], "ledger generation %s" % ledger_head.get("generation")
document = json.loads(raw.decode("utf-8"))
if "storage_format" in document:
    document = json.loads(gzip.decompress(base64.b64decode(document["payload"])).decode("utf-8"))
games = document.get("games") or {}
run_at = status.get("generated_at") or ""
run_day = run_at[:10]
attempted, outcomes, partial = 0, {}, []
for key, game in sorted(games.items()):
    state = game.get("nintendo_japan")
    if not isinstance(state, dict) or not (state.get("attempted_at") or "").startswith(run_day):
        continue
    attempted += 1
    outcomes[state.get("outcome")] = outcomes.get(state.get("outcome"), 0) + 1
    if state.get("outcome") == "budget_exhausted":
        partial.append({"id": key, "name": state.get("name_en"), "attempted_at": state.get("attempted_at"),
                        "checked_at": state.get("checked_at"),
                        "found": [platform for platform in ("NS", "NS2") if isinstance(state.get(platform), dict)]})
print("LEDGER", where, "games", len(games), "japan attempted on", run_day, attempted,
      json.dumps(outcomes, ensure_ascii=False), flush=True)
for item in partial:
    print("PARTIAL", json.dumps(item, ensure_ascii=False), flush=True)
