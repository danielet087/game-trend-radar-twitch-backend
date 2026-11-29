"""Merge a collection's IGDB profiles into the published profile file."""

from __future__ import annotations

import json
from pathlib import Path

from radar_backend.domain.twitch_profiles import PROFILES_KEY, merge_profiles_state
from radar_backend.state.json_snapshot import write_json

PROFILES_PATH = "data/twitch_profiles.json"
TRACKING_PATH = "data/twitch_tracking.json"


def _read(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        # Derived data: an unreadable file is rebuilt from this collection.
        return None


def project_profiles(frontend: Path, payload: dict) -> bool:
    """Write the merged profiles when the collection carried any; True when changed.

    Runs after the snapshot is stored, so it merges against the same tracking
    registry this publication writes. Without a fetched state the file stays.
    """
    incoming = payload.get(PROFILES_KEY)
    if incoming is None:
        return False
    path = frontend / PROFILES_PATH
    existing = _read(path)
    merged = merge_profiles_state(existing, incoming, _read(frontend / TRACKING_PATH))
    if merged == existing:
        return False
    write_json(merged, path)
    return True
