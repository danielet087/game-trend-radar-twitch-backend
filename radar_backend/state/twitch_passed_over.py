"""One file per Taipei day of what the hourly scans passed over; the oldest ones go."""
from __future__ import annotations

import json
from pathlib import Path
import re

from radar_backend.domain.twitch_passed_over import PASSED_OVER_KEY, merge_day, oldest_kept, validate_passed_over
from radar_backend.state.json_snapshot import write_json

PASSED_OVER_PATH = "data/twitch_passed_over/"
_DAY_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")


def project_passed_over(frontend: Path, payload: dict, day: str, hour: str) -> bool:
    """Add this hour to its day; True when written. A payload without the lists changes nothing.

    No page reads this record, so a bad list costs that hour of it, never the
    hour's census.
    """
    value = payload.get(PASSED_OVER_KEY)
    if value is None:
        return False
    folder = frontend / PASSED_OVER_PATH
    path = folder / f"{day}.json"
    try:
        validate_passed_over(value)
        document = merge_day(json.loads(path.read_text(encoding="utf-8")) if path.exists() else None, day, hour, value)
    except (ValueError, KeyError, TypeError) as error:
        print(f"::warning::The games this scan passed over were not recorded ({type(error).__name__}).")
        return False
    write_json(document, path)
    for old in folder.glob("*.json"):
        if _DAY_FILE.fullmatch(old.name) and old.stem < oldest_kept(day):
            old.unlink()
    return True
