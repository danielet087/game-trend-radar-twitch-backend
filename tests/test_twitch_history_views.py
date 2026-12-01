"""The closing view must show exactly what the raw day files show."""
import json

import pytest

from radar_backend.state.twitch_history_views import (
    CLOSE_PATH, COMPACT_PATH, HISTORY_PATH, closing_hour, project_history_views,
)


def game(game_id="1", viewers=10000, **extra):
    return {"game_id": game_id, "game_name": "Example", "viewer_count": viewers, "streamer_count": 5,
            "median_viewer_count": 300, "measurement_started_at": "x", "measurement_finished_at": "x",
            "verification": {"status": "new"}, "tracking": {"status": "active", "notes": "large"},
            "steam_matches": [{"steam_appid": "100"}], "release_experiment": {"rule": "large"},
            "filtered_audience": {"status": "complete"}, "audience_regions": {"zh": {"viewer_count": 3}},
            **extra}


def hour(generated, *games, started=None):
    entry = {"generated_at": generated, "min_viewers": 7000, "stop_reason": "category_directory_exhausted",
             "games": list(games) or [game()]}
    if started:
        entry["collection_started_at"] = started
        entry["collection_schedule"] = {"target_slot": started[:13] + ":00:00Z", "trigger_source": "cloudflare",
                                        "run_id": "1", "run_attempt": "1"}
    return entry


def write_day(root, day, hours):
    path = root / HISTORY_PATH / f"{day}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, "date": day, "timezone": "Asia/Taipei", "hours": hours}, indent=2))
    return f"{HISTORY_PATH}{day}.json"


def view(root, base, day):
    return json.loads((root / base / f"{day}.json").read_text())


def test_the_compact_view_is_no_longer_written_and_its_last_days_age_out(tmp_path):
    # No page reads it since the old Twitch page left (2026-12-01).
    held = {}
    for day in ("2026-11-29", "2026-11-30", "2026-12-01"):
        path = tmp_path / COMPACT_PATH / f"{day}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"schema_version": 1}\n')
        held[day] = path
    day_path = write_day(tmp_path, "2026-12-02", {"2026-12-01T16:00:00Z": hour("2026-12-01T16:20:00Z")})
    project_history_views(tmp_path, day_path)
    assert not (tmp_path / COMPACT_PATH / "2026-12-02.json").exists()
    assert sorted(path.stem for path in (tmp_path / COMPACT_PATH).glob("*.json")) == ["2026-11-30", "2026-12-01"]
    assert (tmp_path / CLOSE_PATH / "2026-12-02.json").exists()
    # Two days later the window has passed them all.
    day_path = write_day(tmp_path, "2026-12-04", {"2026-12-03T16:00:00Z": hour("2026-12-03T16:20:00Z")})
    project_history_views(tmp_path, day_path)
    assert list((tmp_path / COMPACT_PATH).glob("*.json")) == []


def test_close_view_matches_the_page_end_of_day_choice(tmp_path):
    # 23:00 Taipei finished after midnight, so the page replays 22:00.
    day_path = write_day(tmp_path, "2026-11-15", {
        "2026-11-15T13:00:00Z": hour("2026-11-15T13:20:00Z", game("1", viewers=8000)),
        "2026-11-15T14:00:00Z": hour("2026-11-15T14:25:00Z", game("1", viewers=9000), started="2026-11-15T14:05:00Z"),
        "2026-11-15T15:00:00Z": hour("2026-11-15T16:02:00Z", game("1", viewers=9500), started="2026-11-15T15:05:00Z"),
    })
    project_history_views(tmp_path, day_path)
    closing = view(tmp_path, CLOSE_PATH, "2026-11-15")
    assert closing["view"] == "close"
    assert list(closing["hours"]) == ["2026-11-15T14:00:00Z"]
    assert closing["hours"]["2026-11-15T14:00:00Z"]["games"][0]["tracking"] == game()["tracking"]
    assert closing_hour(closing)[1] == "2026-11-15T14:00:00Z"


def test_close_view_rejects_hours_outside_the_taipei_day(tmp_path):
    day_path = write_day(tmp_path, "2026-11-15", {
        # Started the previous Taipei day; the page never shows it in this file.
        "2026-11-14T15:00:00Z": hour("2026-11-14T15:20:00Z", started="2026-11-14T15:05:00Z"),
        "2026-11-14T17:30:00Z": hour("2026-11-14T17:40:00Z"),
    })
    project_history_views(tmp_path, day_path)
    assert not (tmp_path / CLOSE_PATH / "2026-11-15.json").exists()


def test_views_never_lose_hours_to_a_smaller_day_file(tmp_path):
    full = {
        "2026-11-15T13:00:00Z": hour("2026-11-15T13:20:00Z"),
        "2026-11-15T14:00:00Z": hour("2026-11-15T14:20:00Z", game("1", viewers=9000)),
    }
    day_path = write_day(tmp_path, "2026-11-15", full)
    project_history_views(tmp_path, day_path)
    write_day(tmp_path, "2026-11-15", {"2026-11-15T13:00:00Z": hour("2026-11-15T13:30:00Z", game("1", viewers=7777))})
    project_history_views(tmp_path, day_path)
    closing = view(tmp_path, CLOSE_PATH, "2026-11-15")
    assert closing["hours"]["2026-11-15T14:00:00Z"]["games"][0]["viewer_count"] == 9000
    # A newer census for the same closing hour replaces the held one.
    write_day(tmp_path, "2026-11-15", {**full, "2026-11-15T14:00:00Z": hour("2026-11-15T14:40:00Z", game("1", viewers=9100))})
    project_history_views(tmp_path, day_path)
    assert view(tmp_path, CLOSE_PATH, "2026-11-15")["hours"]["2026-11-15T14:00:00Z"]["games"][0]["viewer_count"] == 9100


def test_backfill_closes_every_day_and_changes_nothing_when_repeated(tmp_path):
    days = ["2026-11-10", "2026-11-12", "2026-11-13", "2026-11-14"]
    for day in days:
        write_day(tmp_path, day, {f"{day}T01:00:00Z": hour(f"{day}T01:10:00Z")})
    project_history_views(tmp_path)
    assert sorted(path.stem for path in (tmp_path / CLOSE_PATH).glob("*.json")) == days
    assert not (tmp_path / COMPACT_PATH).exists()
    snapshot = {path: path.read_bytes() for path in tmp_path.rglob("*.json")}
    project_history_views(tmp_path)
    assert snapshot == {path: path.read_bytes() for path in tmp_path.rglob("*.json")}


def test_malformed_view_is_rebuilt_from_raw_and_bad_paths_are_rejected(tmp_path):
    day_path = write_day(tmp_path, "2026-11-15", {"2026-11-15T01:00:00Z": hour("2026-11-15T01:10:00Z")})
    path = tmp_path / CLOSE_PATH / "2026-11-15.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"schema_version": 1, "date": "2026-11-14", "timezone": "Asia/Taipei", "hours": {}}\n')
    project_history_views(tmp_path, day_path)
    assert list(view(tmp_path, CLOSE_PATH, "2026-11-15")["hours"]) == ["2026-11-15T01:00:00Z"]
    with pytest.raises(ValueError):
        project_history_views(tmp_path, "data/twitch_series/2026-11-15.json")
    write_day(tmp_path, "2026-11-16", {})
    (tmp_path / HISTORY_PATH / "2026-11-16.json").write_text('{"schema_version": 2}')
    with pytest.raises(ValueError):
        project_history_views(tmp_path, f"{HISTORY_PATH}2026-11-16.json")
