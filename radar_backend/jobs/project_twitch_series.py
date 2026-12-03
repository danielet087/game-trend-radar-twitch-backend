"""Rebuild the history projections from the database and write them back there.

A temporary folder receives the frontend source's newest snapshot: the
tracking registry and the other inputs the projections read. Once the Twitch
views flag has moved the views to the database, they are rebuilt from the
database-only views source and written back with a compare-and-swap; nothing
is published to the frontend source. Before the move the views are part of
the frontend source and are published there.
"""
from __future__ import annotations

import os
import json
from pathlib import Path
import tempfile

from radar_core.publication import publish_with_retry, snapshot_revision
from radar_backend.jobs.publish_twitch import FRONTEND
from radar_backend.adapters.twitch_http import TwitchClient
from radar_backend.state import twitch_views_store as views_store
from radar_backend.state.twitch_series import SERIES_PATH, project_series, cover_url, _write
from radar_backend.state.twitch_history_views import VIEW_PATHS, project_history_views


def restore_covers(frontend, lookup):
    """Fetch only missing category artwork; never change observation history."""
    path = frontend / SERIES_PATH / "index.json"
    index = json.loads(path.read_text())
    missing = [game_id for game_id, game in index["games"].items() if not cover_url(game.get("box_art_url"))]
    if not missing:
        return 0
    found = lookup(missing)
    restored = 0
    for game_id in missing:
        cover = cover_url(getattr(found.get(game_id), "box_art_url", None))
        if cover:
            index["games"][game_id]["box_art_url"] = cover
            restored += 1
    _write(path, index)
    return restored


def main():
    from radar_core.storage.workspace import DatabaseWorkspace, hydrate_directory

    revision = snapshot_revision({"schema": 1, "code": os.environ["GITHUB_SHA"],
                                  "run": os.environ["GITHUB_RUN_ID"],
                                  "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1")})
    client_id, client_secret = os.environ.get("TWITCH_CLIENT_ID", "").strip(), os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    client = TwitchClient(client_id, client_secret) if client_id and client_secret else None

    def project(frontend):
        project_series(frontend)
        project_history_views(frontend)
        if client:
            restored = restore_covers(frontend, client.get_games_by_ids)
            print(f"Restored {restored} missing Twitch category covers.")
    with tempfile.TemporaryDirectory(prefix="radar-twitch-series.") as temporary:
        frontend = Path(temporary) / "frontend"
        # The flag is read from the same snapshot as the registry the projection uses.
        hydrate_directory(frontend, FRONTEND)
        if views_store.views_mode(frontend) == "primary":
            head = views_store.materialize(frontend)
            project(frontend)
            result = views_store.sync(frontend, payload_revision=revision, base_generation=head["generation"])
            print("Twitch history projected in the database views source: "
                  + " ".join(f"{key}={value}" for key, value in result.items()))
            return
        repository = DatabaseWorkspace(frontend, FRONTEND, disposable_workspace=True)
        receipt = publish_with_retry(repository, project, paths=(SERIES_PATH, *VIEW_PATHS),
            message="data: project compact Twitch game history", input_revision=revision,
            payload_revision=revision)
        print(f"Published Twitch history to the database at {receipt.published_revision}.")


if __name__ == "__main__":
    main()
