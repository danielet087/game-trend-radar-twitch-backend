"""Fetch IGDB profiles for Twitch-only games after a collection.

Best effort: any failure leaves the published profiles as they are and never
fails the collection. One IGDB request per 100 games; errors are logged by
type or status only, never with response bodies or credentials.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
from typing import Callable

from radar_backend.adapters.twitch_http import TwitchClient
from radar_backend.domain.twitch_newness import parse_timestamp, timestamp
from radar_backend.domain.twitch_profiles import (
    BATCH_SIZE, build_profile, normalize_profiles_state, profile_query, profile_targets,
)

IGDB_URL = "https://api.igdb.com/v4/games"
TIME_LIMIT_SECONDS = 60.0
logger = logging.getLogger(__name__)


def fetch_twitch_profiles(payload: dict, steam_catalog: dict | None, credentials, *,
                          client_factory: Callable[..., TwitchClient] = TwitchClient,
                          monotonic: Callable[[], float] = time.monotonic,
                          time_limit: float = TIME_LIMIT_SECONDS) -> dict | None:
    """The profiles state for this collection, or None when there is nothing to add."""
    try:
        try:
            now = parse_timestamp(payload.get("generated_at"))
        except (TypeError, ValueError):
            now = datetime.now(timezone.utc)
        targets = profile_targets(payload.get("tracking_state"), steam_catalog, now)
        if not targets:
            return None
        by_igdb: dict[str, list[str]] = {}
        for twitch_id, igdb_id in targets.items():
            by_igdb.setdefault(igdb_id, []).append(twitch_id)
        ids = sorted(by_igdb, key=int)
        started = monotonic()
        client = client_factory(credentials.client_id, credentials.client_secret, timeout_seconds=20.0)
        client.authenticate()
        rows = []
        for offset in range(0, len(ids), BATCH_SIZE):
            remaining = time_limit - (monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("profile_time_limit")
            response = client.session.post(
                IGDB_URL, data=profile_query(ids[offset:offset + BATCH_SIZE]),
                headers={"Client-ID": client.client_id, "Authorization": f"Bearer {client.access_token}"},
                timeout=min(20.0, remaining),
            )
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError("invalid_igdb_response")
            rows.extend(page)
        checked = timestamp(now)
        games = {}
        for row in rows:
            key = str(row.get("id")) if isinstance(row, dict) else ""
            for twitch_id in by_igdb.get(key, []):
                profile = build_profile(row, twitch_id, checked)
                if profile is not None:
                    games[twitch_id] = profile
        state = normalize_profiles_state({"schema_version": 1, "updated_at": checked, "games": games})
        logger.info("IGDB profiles: %d of %d Twitch-only games", len(state["games"]), len(targets))
        return state
    except Exception as error:  # Optional: the collection and its publication go on.
        status = getattr(getattr(error, "response", None), "status_code", None)
        logger.warning("IGDB profiles unavailable (%s); published profiles stay as they are",
                       status or type(error).__name__)
        return None
