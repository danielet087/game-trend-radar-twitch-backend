"""Steam's exact Taiwan-store release for Twitch games matched to one Steam page.

Owner 2026-12-07: a Twitch game that maps to Steam is timed by Steam. A game
in the Steam catalog takes the catalog's release; a game still waiting for
the Steam list (tracked now, or paused until its launch window) is looked up
on Steam's Store once a day, a few per hour. Ended games are left alone.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

LOOKUP_LIMIT = 10
RECHECK_HOURS = 24


def apply_steam_release_dates(
    tracking: dict,
    discovery: dict | None,
    catalog: list[dict],
    now: datetime,
    *,
    deadline: float | None,
    monotonic: Callable[[], float],
    lookup,
    lookup_errors: tuple,
    stop_errors: tuple,
    apply_steam_release,
    sources,
    timestamp,
    parse_timestamp,
    awaiting_reasons,
    non_game_ids=(),
    lookup_limit: int = LOOKUP_LIMIT,
    recheck_hours: int = RECHECK_HOURS,
    timedelta_type=timedelta,
) -> dict:
    by_appid = {str(steam["steam_appid"]): steam for steam in catalog}
    report = {"catalog": 0, "store": 0, "lookups": 0, "lookup_failures": 0,
              "changed_game_ids": [], "stop_reason": "complete"}
    rows = (discovery or {}).get("games") or {}
    for game_id in sorted(tracking["games"], key=int):
        entry = tracking["games"][game_id]
        row = rows.get(game_id)
        if entry.get("status") == "excluded" or game_id in non_game_ids or not isinstance(row, dict):
            continue
        twitch = sources(entry).get("twitch_new")
        appids = [str(value) for value in row.get("steam_appids") or []]
        if twitch is None or row.get("status") != "matched" or len(appids) != 1:
            continue
        appid = appids[0]
        steam = by_appid.get(appid)
        if steam is not None:
            release = {"steam_appid": appid, "release_at": steam["release_at"]}
            report["catalog"] += 1
        elif twitch.get("status") == "active" or (
                twitch.get("status") == "expired" and twitch.get("status_reason") in awaiting_reasons):
            check = twitch.get("steam_release_check") if isinstance(twitch.get("steam_release_check"), dict) else {}
            try:
                checked = parse_timestamp(check.get("checked_at"))
            except (ValueError, TypeError):
                checked = None
            if (check.get("steam_appid") != appid or checked is None
                    or checked + timedelta_type(hours=recheck_hours) <= now):
                if report["stop_reason"] != "complete" or report["lookups"] >= lookup_limit:
                    continue
                report["lookups"] += 1
                try:
                    found = lookup(appid, now, deadline=deadline, monotonic=monotonic)
                except stop_errors:
                    report["stop_reason"] = "deadline"
                    continue
                except lookup_errors:
                    # A failed lookup keeps whatever timing the game had.
                    report["lookup_failures"] += 1
                    continue
                check = {"steam_appid": appid, "checked_at": timestamp(now), "release_at": found}
                twitch["steam_release_check"] = check
            release = ({"steam_appid": appid, "release_at": check["release_at"]}
                       if check.get("release_at") else None)
            report["store"] += release is not None
        else:
            continue
        if apply_steam_release(entry, release, now, non_game_ids=non_game_ids):
            report["changed_game_ids"].append(game_id)
    if report["changed_game_ids"]:
        tracking["updated_at"] = timestamp(now)
    return report
