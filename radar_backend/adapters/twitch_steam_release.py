"""Compose Steam release timing for Twitch tracking with a keyless Store Browse lookup."""

from __future__ import annotations

from datetime import datetime
import json
from typing import Callable

import requests
from urllib3.util import Timeout

from radar_backend.adapters.steam_twitch_mapping import _deadline
from radar_backend.adapters.twitch_tracking import _sources, reconcile_tracking_entry
from radar_backend.application import twitch_steam_release as _application
from radar_backend.domain import twitch_tracking as rules
from radar_backend.domain.twitch import CollectionDeadlineExceeded
from radar_backend.domain.twitch_newness import parse_timestamp, timestamp

STORE_BROWSE_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"


def steam_store_release(appid: str, now: datetime, *, deadline: float | None,
                        monotonic: Callable[[], float]) -> str | None:
    """Steam's exact Taiwan-store release instant for one AppID, or None."""
    _deadline(deadline, monotonic)
    remaining = deadline - monotonic() if deadline is not None else 20.0
    payload = {"ids": [{"appid": int(appid)}],
               "context": {"country_code": "TW", "language": "english", "steam_realm": 1},
               "data_request": {"include_release": True}}
    # Only the fixed endpoint is requested; credentials and redirects are never used.
    response = requests.get(
        STORE_BROWSE_URL, params={"input_json": json.dumps(payload)},
        timeout=Timeout(total=min(20.0, remaining), connect=min(10.0, remaining),
                        read=min(20.0, remaining)),
        allow_redirects=False,
    )
    _deadline(deadline, monotonic)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Steam Store Browse requires a complete HTTP 200 response")
    return rules.store_browse_release(response.json(), appid, now, timestamp_fn=timestamp)


def apply_steam_release(entry: dict, steam: dict | None, now: datetime, *, non_game_ids=()) -> bool:
    return rules.apply_steam_release(
        entry, steam, now, non_game_ids=non_game_ids, timestamp_fn=timestamp,
        parse_timestamp_fn=parse_timestamp, sources_fn=_sources,
        reconcile_tracking_entry_fn=reconcile_tracking_entry,
    )


def apply_steam_release_dates(tracking: dict, discovery: dict | None, catalog: list[dict],
                              now: datetime, *, deadline: float | None,
                              monotonic: Callable[[], float], non_game_ids=()) -> dict:
    return _application.apply_steam_release_dates(
        tracking, discovery, catalog, now, deadline=deadline, monotonic=monotonic,
        lookup=steam_store_release,
        lookup_errors=(requests.RequestException, ValueError, TypeError),
        stop_errors=(CollectionDeadlineExceeded,),
        apply_steam_release=apply_steam_release, sources=_sources,
        timestamp=timestamp, parse_timestamp=parse_timestamp,
        awaiting_reasons=rules.AWAITING_REASONS, non_game_ids=non_game_ids,
    )
