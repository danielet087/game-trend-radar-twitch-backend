"""What one hourly scan passed over, kept because Twitch has no past rankings.

Two lists are lost unless they are stored (owner 2026-12-23): games in the
directory whose release is too long ago to be measured, and newer games that
were measured but stay below the audience gate. The ranks of the measured games
come with their viewers, so a passed-over game's audience can be estimated from
its neighbours. Only names, ranks and totals: nothing about a single channel,
and no extra Twitch request. No page reads this yet.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping

PASSED_OVER_KEY = "twitch_passed_over"
KEEP_DAYS = 60
OLD_RELEASE = "igdb_release_outside_window"


def _count(value: Any, least: int = 0) -> bool:
    return type(value) is int and value >= least


def passed_over(
    ranks: Mapping[str, int], excluded: list[dict], measured: Mapping[str, dict],
    tracked_ids: set[str], min_viewers: int,
) -> dict:
    """One hour: ``skipped`` [id, rank], ``below`` [id, rank, viewers, channels], ``measured`` [rank, viewers]."""
    skipped = [row for row in excluded if row["reason"] == OLD_RELEASE and row["game_id"] in ranks]
    below = [row for game_id, row in measured.items()
             if row["viewer_count"] < min_viewers and game_id not in tracked_ids]
    games = {
        row["game_id"]: [row["game_name"], row.get("igdb_id"),
                         (row.get("release_evidence") or {}).get("first_release_date")]
        for row in skipped + below
    }
    return {
        "seen": len(ranks),
        "games": games,
        "skipped": sorted(([row["game_id"], ranks[row["game_id"]]] for row in skipped), key=lambda item: item[1]),
        "below": sorted(([row["game_id"], ranks[row["game_id"]], row["viewer_count"], row["streamer_count"]]
                         for row in below), key=lambda item: item[1]),
        "measured": sorted([ranks[game_id], row["viewer_count"]] for game_id, row in measured.items()),
    }


def validate_passed_over(value: Any) -> None:
    """Refuse anything but ids, names, release dates, ranks and totals."""
    if not isinstance(value, dict) or set(value) != {"seen", "games", "skipped", "below", "measured"}:
        raise ValueError("Invalid passed-over games")
    seen, games = value["seen"], value["games"]
    if not _count(seen) or not isinstance(games, dict):
        raise ValueError("Invalid passed-over games")
    for game_id, row in games.items():
        if (not str(game_id).isdigit() or not isinstance(row, list) or len(row) != 3
                or not isinstance(row[0], str) or not row[0]
                or not all(item is None or isinstance(item, (str, int)) for item in row[1:])):
            raise ValueError("Invalid passed-over game")
    listed = []
    for name, width in (("skipped", 2), ("below", 4)):
        for row in value[name]:
            if (not isinstance(row, list) or len(row) != width or row[0] not in games
                    or not _count(row[1], 1) or row[1] > seen or not all(_count(item) for item in row[2:])):
                raise ValueError(f"Invalid passed-over {name} row")
            listed.append(row[0])
    if len(listed) != len(set(listed)) or set(listed) != set(games):
        raise ValueError("A passed-over game is listed twice or not at all")
    for row in value["measured"]:
        if not isinstance(row, list) or len(row) != 2 or not _count(row[0], 1) or row[0] > seen or not _count(row[1]):
            raise ValueError("Invalid passed-over measured row")


def merge_day(document: dict | None, day: str, hour: str, value: dict) -> dict:
    """The day's file with this hour in it; names are kept once per day."""
    document = document or {"schema_version": 1, "date": day, "timezone": "Asia/Taipei", "games": {}, "hours": {}}
    if (document.get("schema_version") != 1 or document.get("date") != day
            or not isinstance(document.get("games"), dict) or not isinstance(document.get("hours"), dict)):
        raise ValueError("Existing passed-over file is malformed; refusing to overwrite it")
    return {
        **document,
        "games": {**document["games"], **value["games"]},
        "hours": dict(sorted({**document["hours"], hour: {
            name: value[name] for name in ("seen", "skipped", "below", "measured")}}.items())),
    }


def oldest_kept(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=KEEP_DAYS - 1)).isoformat()
