"""Read-only (2026-12-10): the Steam backend's Git data files vs its database source.

Before the 34 files leave the backend's Git, list for each one whether the
database source holds it and whether the Git copy still matches, and run the
hourly job's frozen-cohort check on the database copies. Nothing is written.
"""
import hashlib
import json
import subprocess
from pathlib import Path

from radar_core.storage import primary

root = Path(".").resolve()
source = primary.infer_source(root)
tracked = subprocess.run(["git", "ls-files", "data", "experiments", "reports"],
                         capture_output=True, text=True, check=True).stdout.split()
head, files = primary.read_files(source)
digest = lambda raw: hashlib.sha256(raw).hexdigest()
print("HEAD", json.dumps({"source": source, "generation": head.get("generation"),
                          "files_in_db": len(files), "db_bytes": sum(map(len, files.values())),
                          "tracked": len(tracked)}), flush=True)
for name in tracked:
    git_raw = (root / name).read_bytes()
    db_raw = files.get(name)
    print("FILE", json.dumps({"path": name, "in_db": db_raw is not None,
                              "same": db_raw is not None and digest(db_raw) == digest(git_raw),
                              "git_bytes": len(git_raw), "db_bytes": None if db_raw is None else len(db_raw)}),
          flush=True)
print("DB_ONLY", json.dumps(sorted(set(files) - set(tracked))), flush=True)
frozen = "experiments/steam_official_nearfirst_20260922/"
queue = json.loads(files[frozen + "source_queue.json"])
checkpoint = json.loads(files[frozen + "checkpoint.json"])
assert len(queue) == 1317
assert checkpoint["cohort"] == "steam_fresh_20260922_post_adult_1317_near_release"
print("CATCHUP_INPUT_OK original_cohort=1317 confirmed=" + str(len(checkpoint["official_results"])), flush=True)
ledger = json.loads(files["data/steam_adult_exclusion.json"])
keep = {4005870, 1032980, 3850550, 4450390, 3464000}
print("LEDGER", json.dumps({"rows": len(ledger.get("games") or []),
                            "has_test_rows": keep <= {row.get("appid") for row in ledger.get("games") or []}}))
