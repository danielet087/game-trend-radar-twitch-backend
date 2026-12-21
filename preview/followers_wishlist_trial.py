"""Read-only trial (2026-12-21): which games the "top 2,000 wishlist rank
skips the third-party <4,000 gate" change admits today. Hydrates the Steam
backend's source from the database into this runner only, uses today's
stored rank (fetches the Store rank only if it is stale), and writes nothing
anywhere."""
from collections import Counter
from datetime import datetime, timezone
import json
import subprocess
import sys
from pathlib import Path

import requests

from radar_backend.adapters import scheduler_status
from radar_backend.domain import wishlist_rank
from radar_backend.domain.official_queue import WISHLIST_TOP_SOURCE
from radar_backend.jobs import wishlist_rank as job

subprocess.run([sys.executable, "-m", "radar_core.storage.primary", "hydrate", "--root", ".",
                "--source", "danielet087/game-trend-radar-backend@main"], check=True)
now = datetime.now(timezone.utc)
rank_path = Path(wishlist_rank.RANK_PATH)
stored = json.loads(rank_path.read_text(encoding="utf-8")) if rank_path.is_file() else None
ranks, status = wishlist_rank.usable_ranks(stored, now)
print("STORED RANK status", status, "fetched", stored and stored.get("fetched_at"), "total", stored and stored.get("total"))
if ranks is None:
    session = requests.Session()
    session.headers["User-Agent"] = "GameTrendRadarWishlistRank/1.0"
    snap = wishlist_rank.build_snapshot(job.fetch_appids(session, interval=3.0), fetched_at=now)
    rank_path.write_text(json.dumps(snap), encoding="utf-8")
    ranks = snap["ranks"]
    print("FETCHED RANK total", snap["total"])
pre = json.loads(Path("data/steam_prefilter_state.json").read_text(encoding="utf-8"))
eli = json.loads(Path("data/steam_candidates_eligible.json").read_text(encoding="utf-8"))
print("PREFILTER updated", pre.get("updated_at"), "complete", pre.get("complete"),
      "ELIGIBLE screened", eli.get("screened_at"), "games", len(eli.get("games", [])))
third = {aid: (rec or {}).get("third_party_followers") for aid, rec in pre.get("games", {}).items()}
new = scheduler_status.export_status(output=Path("output/trial_new.json"), now=now)
print("SUMMARY", json.dumps(new["summary"]))
print("SOURCE_STATUS", json.dumps({k: v for k, v in new["source_status"].items()
                                    if k not in ("wishlist_cold_appids", "parked_group_xml_appids")}))
print("SOURCES", json.dumps(Counter(r["source"] for r in new["queue"])))
print("TIERS cold", sum(r["cold"] for r in new["queue"]), "not cold", sum(not r["cold"] for r in new["queue"]))
admitted = [r for r in new["queue"] if r["source"] == WISHLIST_TOP_SOURCE]
print("ADMITTED", len(admitted))
for r in sorted(admitted, key=lambda r: ranks.get(str(r["appid"]), 10**9)):
    aid = str(r["appid"])
    print(f'  pos {r["position"]:>4} rank {ranks.get(aid)!s:>5} third {third.get(aid)!s:>6} '
          f'{r["release_date"]} {aid} {r["name"]}')
# Top-2,000 games under the gate that today's set lists but the queue skips
# (already checked, date not exact, etc.), for context only.
listed = {str(int(g["appid"])) for g in eli.get("games", [])}
under = [a for a in listed if ranks.get(a, 10**9) <= wishlist_rank.PRIORITY_RANK_LIMIT
         and isinstance(third.get(a), (int, float)) and third[a] < 4000]
print("TOP2000 listed under 4000 (any state)", len(under), "admitted now", len(admitted))
print("first 30 positions:")
for r in new["queue"][:30]:
    print(f'  {r["position"]:>3} rank {ranks.get(str(r["appid"]))!s:>5} cold={r["cold"]} {r["source"]} {r["appid"]} {r["name"]}')
