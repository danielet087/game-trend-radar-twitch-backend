"""Read-only trial of the Steam queue's demo listing (2026-12-09).

Runs the Steam backend branch's Twitch intake collect on the hydrated state
with the stored Twitch evidence of every game waiting on an exact Taiwan date,
applies the batch to local copies only and prints what would be listed. The
evidence pin is skipped; nothing is published or written to the database.
"""
import json
import sys
from pathlib import Path

from radar_core.storage import primary_store

primary_store.pin_evidence = lambda *args, **kwargs: None  # read only: no evidence pin

from radar_backend.adapters.twitch_intake import read_json, write_json, apply_queue_batch, CHECKPOINT, MASTER, STATE
from radar_backend.jobs.reconcile_twitch_official_queue import collect_from_database

OUT = Path(sys.argv[1])
ASKED = {4272560, 4418080, 4224290, 4547180}
WAITING = {"uncertain_taiwan_store_date", "uncertain_steam_date"}


def show(kind, **fields):
    print("TRIAL", json.dumps({"kind": kind, **fields}, ensure_ascii=False), flush=True)


master, state, checkpoint = read_json(MASTER), read_json(STATE, optional=True), read_json(CHECKPOINT)
games = (state or {}).get("games") or {}
waiting = {int(key) for key, row in games.items()
           if isinstance(row, dict) and row.get("status") == "pending" and row.get("reason") in WAITING}
recheck = frozenset(ASKED | waiting)
keys = ("status", "reason", "retry_at", "note", "demo_listing", "updated_at")
for appid in sorted(recheck):
    row = games.get(str(appid)) or {}
    show("before", appid=appid, **{key: row.get(key) for key in keys},
         twitch_game_id=(row.get("twitch_admission") or {}).get("twitch_game_id"))
paths = [Path("data/steam_followers_cache.json"), Path("data/steam_followers_checkpoint.json"),
         Path("experiments/steam_official_followers_20260922/checkpoint.json"),
         Path("experiments/steam_official_nearfirst_20260922/checkpoint.json")]
caches = [checkpoint, *(read_json(p) for p in paths if p.is_file())]
batch = collect_from_database(master, state, caches=caches, max_seconds=300, recheck=recheck)
show("batch", stop_reason=batch.get("stop_reason"), records=[row.get("appid") for row in batch["records"]],
     updated=sorted(int(key) for key in batch["state_updates"]), active=len(batch.get("active_twitch_appids") or []))
new_master, new_state, _ = apply_queue_batch(master, state, checkpoint, batch)
after = new_state.get("games") or {}
for appid in sorted(recheck):
    row = after.get(str(appid)) or {}
    show("after", appid=appid, **{key: row.get(key) for key in keys},
         twitch_game_id=(row.get("twitch_admission") or {}).get("twitch_game_id"))
listed = sorted(int(key) for key, row in after.items() if isinstance(row, dict) and row.get("status") == "accepted"
                and isinstance(row.get("demo_listing"), dict))
master_ids = {int(row["appid"]) for row in new_master.get("games") or [] if isinstance(row, dict) and "appid" in row}
show("listed", appids=listed, in_master=sorted(set(listed) & master_ids),
     master_before=len(master.get("games") or []), master_after=len(new_master.get("games") or []))
OUT.parent.mkdir(parents=True, exist_ok=True)
write_json(OUT, new_state)
