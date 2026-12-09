"""Read-only: the official checkpoint's acknowledged baseline from the database (2026-12-09).

Reads the backend source's current database head and asks the branch's
acknowledged_baseline for that manifest digest, as the final checkpoint save
does for a database-only publication, then compares it with the hydrated files.
Nothing is written.
"""
import json
from pathlib import Path

from radar_core.storage import primary
from radar_backend.publication.official_checkpoint import (
    CHECKPOINT, MASTER, _is_git_commit, acknowledged_baseline,
)
from radar_backend.publication.steam import read_json

root = Path(".").resolve()
source = primary.infer_source(root)
head, _ = primary.read_files(source, [CHECKPOINT])
digest = head["manifest_digest"]
baseline, present = acknowledged_baseline(root, digest)
local = {"checkpoint": read_json(root / CHECKPOINT, optional=True), "master": read_json(root / MASTER, optional=True)}
print("ACK", json.dumps({
    "source": source, "generation": head.get("generation"), "digest": digest,
    "digest_is_git_commit": _is_git_commit(root, digest), "present": present,
    "same_as_hydrated": baseline == local,
    "checkpoint_results": len((baseline["checkpoint"] or {}).get("official_results") or {}),
    "master_games": len((baseline["master"] or {}).get("games") or []),
}), flush=True)
