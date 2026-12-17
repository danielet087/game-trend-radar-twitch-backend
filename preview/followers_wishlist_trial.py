"""Read-only trial (2026-12-17): the Followers queue order with the Steam
popular wishlist rank, next to today's order. Hydrates the Steam backend's
source from the database into this runner only, fetches the Store rank
(Store search, no Community XML), and writes nothing anywhere."""
from datetime import datetime, timezone
import json
import subprocess
import sys
from pathlib import Path

import requests

from radar_backend.adapters import scheduler_status
from radar_backend.domain import wishlist_rank
from radar_backend.jobs import wishlist_rank as job

subprocess.run([sys.executable, "-m", "radar_core.storage.primary", "hydrate", "--root", ".",
                "--source", "danielet087/game-trend-radar-backend@main"], check=True)
now = datetime.now(timezone.utc)
session = requests.Session()
session.headers["User-Agent"] = "GameTrendRadarWishlistRank/1.0"
ids = job.fetch_appids(session, interval=1.5)
snap = wishlist_rank.build_snapshot(ids, fetched_at=now)
print("RANK total", snap["total"], "fetched", snap["fetched_at"])
rank_path = Path(wishlist_rank.RANK_PATH)
rank_path.unlink(missing_ok=True)
old = scheduler_status.export_status(output=Path("output/trial_old.json"), now=now)
rank_path.write_text(json.dumps(snap), encoding="utf-8")
new = scheduler_status.export_status(output=Path("output/trial_new.json"), now=now)
ranks = snap["ranks"]
print("OLD summary", json.dumps(old["summary"]))
print("NEW summary", json.dumps(new["summary"]))
print("NEW source_status", json.dumps({k: v for k, v in new["source_status"].items()
                                       if k != "wishlist_cold_appids"}))
old_pos = {r["appid"]: r["position"] for r in old["queue"]}
watch = [4045720, 2411680, 2581850, 4266320, 4454130, 2366590, 3814960]
for aid in watch:
    row = next((r for r in new["queue"] if r["appid"] == aid), None)
    print("WATCH", aid, "rank", ranks.get(str(aid)), "old", old_pos.get(aid),
          "new", row and row["position"], row and row["name"])
print("NEW first 40:")
for r in new["queue"][:40]:
    print(f'  {r["position"]:>3} old {old_pos.get(r["appid"])!s:>4} rank {ranks.get(str(r["appid"]))!s:>5} '
          f'cold={r["cold"]} {r["release_date"]} {r["source"]} {r["appid"]} {r["name"]}')
first_cold = next((r["position"] for r in new["queue"] if r["cold"]), None)
print("first cold position", first_cold, "of", len(new["queue"]))
