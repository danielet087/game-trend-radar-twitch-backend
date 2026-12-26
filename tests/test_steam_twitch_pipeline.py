"""Offline production input and publication race checks for dual sources."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re

import pytest

from radar_core.storage import primary
from radar_core.storage.sql import StorageError
from radar_backend.adapters import database_inputs
from scripts import load_twitch_tracking as loader
from tests import database as fixtures
from radar_backend.adapters.twitch_snapshot import merge_mapping_state, merge_tracking_state, store_snapshot
from tests.test_twitch_tracking_storage import tracking_state, tracked_snapshot


def steam_catalog():
    return {"version": 2, "generated_at": "2026-09-28T17:17:00Z", "count": 1, "games": [{
        "appid": 100, "name": "Steam game", "followers": 5000, "release_precision": "day",
        "release_start": "2026-09-20", "release_end": "2026-09-20", "tags": ["Action"],
    }]}


def mapping_state(appid="100", at="2026-09-28T17:17:00Z", *, game_id="1"):
    from radar_backend.adapters.steam_twitch_mapping import METHOD, normalize_steam_catalog

    steam = normalize_steam_catalog(steam_catalog(), datetime(2026, 9, 28, tzinfo=timezone.utc))[0]
    steam["steam_appid"] = appid
    return {"schema_version": 1, "updated_at": at, "games": {appid: {
        "steam_appid": appid, "steam": steam, "status": "matched", "igdb_id": "200",
        "twitch_game_id": game_id, "checked_at": at, "retry_at": None, "method": METHOD,
    }}}


def input_documents(**changes):
    """The four collection inputs as the frontend source stores them."""
    documents = {database_inputs.TRACKING: tracking_state(), database_inputs.CATALOG: steam_catalog(),
                 database_inputs.MAPPING: mapping_state(), database_inputs.DISCOVERY: discovery_bootstrap()}
    names = {"tracking": database_inputs.TRACKING, "catalog": database_inputs.CATALOG,
             "mapping": database_inputs.MAPPING, "discovery": database_inputs.DISCOVERY}
    for name, value in changes.items():
        if value is MISSING:
            del documents[names[name]]
        else:
            documents[names[name]] = value
    return documents


MISSING = object()


def discovery_bootstrap():
    return {"schema_version": 1, "updated_at": None, "games": {}}


def test_bundle_is_read_from_one_database_snapshot(database):
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **input_documents()})
    head = fixtures.head(database)
    bundle = loader.load_published_inputs()
    proof = {"provider": "turso", "source_id": fixtures.FRONTEND, "revision": head["revision"],
             "manifest_digest": head["manifest_digest"], "generation": head["generation"]}
    assert bundle["source_snapshot"] == proof
    assert bundle["steam_catalog"] == {**steam_catalog(), "_source_snapshot": proof}
    assert bundle["tracking_state"] == loader.validate_persisted_tracking(tracking_state())
    assert bundle["steam_mapping_state"] == loader.validate_persisted_mapping(mapping_state())
    assert bundle["steam_discovery_state"] == discovery_bootstrap()
    # A Git commit is never the proof of a database read.
    assert "source_commit" not in bundle and "_source_commit" not in bundle["steam_catalog"]


@pytest.mark.parametrize("bad", [None, {}, {"schema_version": 1, "updated_at": None, "games": []}])
def test_existing_corrupt_mapping_stops_bundle_without_creating_outputs(tmp_path, monkeypatch, database, bad):
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **input_documents(mapping=bad)})
    monkeypatch.setattr("sys.argv", ["loader", "--output", str(tmp_path / "tracking.json"),
                                   "--steam-output", str(tmp_path / "steam.json"), "--mapping-output", str(tmp_path / "mapping.json")])
    with pytest.raises(ValueError):
        loader.main()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ["tracking", "catalog", "mapping", "discovery"])
def test_a_missing_or_unreadable_input_document_fails_closed(database, name):
    """Nothing is bootstrapped from an absent document: the database has held all four since the move."""
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **input_documents(**{name: MISSING})})
    with pytest.raises(StorageError) as missing:
        loader.load_published_inputs()
    assert missing.value.code == "INVALID_TWITCH_DATABASE_INPUT"
    path = {"tracking": database_inputs.TRACKING, "catalog": database_inputs.CATALOG,
            "mapping": database_inputs.MAPPING, "discovery": database_inputs.DISCOVERY}[name]
    fixtures.commit(database, {path: b"{broken"})
    with pytest.raises(StorageError) as broken:
        loader.load_published_inputs()
    assert broken.value.code == "INVALID_TWITCH_DATABASE_INPUT"


def test_an_unavailable_database_is_never_an_empty_bundle(monkeypatch):
    def unavailable(*args, **kwargs):
        raise StorageError("AUTHORIZATION_FAILED", "fixture")

    monkeypatch.setattr(primary, "read_files", unavailable)
    with pytest.raises(StorageError) as failure:
        loader.load_published_inputs()
    assert failure.value.code == "AUTHORIZATION_FAILED"


def test_mapping_race_unions_new_ids_without_rewinding_corrected_steam_date():
    old = mapping_state(at="2026-09-28T17:17:00Z")
    newer = deepcopy(old)
    newer["updated_at"] = "2026-09-29T17:17:00Z"
    newer["games"]["100"]["steam"].update(release_at="2026-11-01T00:00:00Z", is_recent=False)
    old["games"].update(mapping_state("101")["games"])
    result = merge_mapping_state(newer, old)
    assert set(result["games"]) == {"100", "101"}
    assert result["games"]["100"]["steam"]["release_at"] == "2026-11-01T00:00:00Z"
    assert result["games"]["100"]["steam"]["is_recent"] is False
    assert result["updated_at"] == newer["updated_at"]


def test_same_twitch_id_race_retains_twitch_and_steam_sources_and_expired_tombstone():
    newer = loader.validate_persisted_tracking(tracking_state(at="2026-09-29T17:17:00Z"))
    stale = loader.validate_persisted_tracking(tracking_state())
    steam = mapping_state()["games"]["100"]["steam"]
    stale["games"]["1"]["tracking_sources"]["steam:100"] = {
        "source": "steam_recent_release", "steam_appid": "100", "steam": steam,
        "first_seen_at": stale["updated_at"], "updated_at": stale["updated_at"],
        "release_at": steam["release_at"], "release_source": "steam_taiwan_store",
        "expires_at": steam["expires_at"], "status": "active", "status_reason": "within_release_window",
        "enrollment": {"source": "steam_recent_release", "observed_at": stale["updated_at"]},
    }
    merged = merge_tracking_state(newer, stale)
    assert set(merged["games"]["1"]["tracking_sources"]) == {"twitch_new", "steam:100"}
    assert merged["games"]["1"]["status"] == "active"
    terminal = deepcopy(merged)
    terminal["updated_at"] = "2026-10-22T17:17:00Z"
    terminal["games"]["1"]["updated_at"] = terminal["updated_at"]
    for source in terminal["games"]["1"]["tracking_sources"].values():
        source.update(status="expired", updated_at=terminal["updated_at"])
    result = merge_tracking_state(terminal, stale)
    assert result["games"]["1"]["status"] == "expired"
    assert all(source["status"] == "expired" for source in result["games"]["1"]["tracking_sources"].values())


def test_corrupt_published_mapping_fails_before_any_snapshot_writes(tmp_path):
    existing = tmp_path / "data/twitch_steam_mapping.json"
    existing.parent.mkdir()
    existing.write_text("null")
    payload = tracked_snapshot()
    payload["steam_mapping_state"] = mapping_state()
    with pytest.raises(ValueError):
        store_snapshot(payload, tmp_path)
    assert list(tmp_path.rglob("*.json")) == [existing]
    assert existing.read_text() == "null"


def test_mapping_and_sources_are_archived_with_real_observation_and_receipt(tmp_path):
    payload = tracked_snapshot(0, 0, None)
    payload["steam_mapping_state"] = mapping_state()
    payload["tracked_games"][0]["steam_matches"] = [mapping_state()["games"]["100"]["steam"]]
    relative = store_snapshot(payload, tmp_path)
    assert (tmp_path / "data/twitch_steam_mapping.json").exists()
    assert (tmp_path / "data/twitch_tracking.json").exists()
    assert (tmp_path / "data/twitch_collection_status.json").exists()
    saved = json.loads((tmp_path / relative).read_text())["hours"]["2026-09-28T16:00:00Z"]["games"]
    assert len(saved) == 1 and saved[0]["viewer_count"] == 0
    assert saved[0]["steam_matches"] == payload["tracked_games"][0]["steam_matches"]


def test_production_workflow_loads_dual_inputs_and_only_a_dispatch_starts_it():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/collect.yml").read_text()
    assert re.search(r"\non:\n  workflow_dispatch:\n    inputs:\n", text)
    assert not re.search(r"^  (schedule|push|workflow_run):", text, re.MULTILINE)
    load = next(line for line in text.splitlines() if "run: python -m scripts.load_twitch_tracking" in line)
    collect = next(line for line in text.splitlines() if "run: python -m scripts.update_twitch" in line)
    assert "--steam-output output/steam_catalog_input.json" in load
    assert "--mapping-output output/twitch_steam_mapping_input.json" in load
    assert "--discovery-output output/twitch_steam_discovery_input.json" in load
    assert "--steam-catalog output/steam_catalog_input.json" in collect
    assert "--steam-mapping output/twitch_steam_mapping_input.json" in collect
    assert "--steam-discovery output/twitch_steam_discovery_input.json" in collect
    assert "FORCE_COLLECTION: ${{ inputs.force || false }}" in text


def test_a_merge_starts_only_the_tests():
    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    started = {path.name for path in workflows.glob("*.yml") if re.search(r"^  push:", path.read_text(), re.MULTILINE)}
    assert started == {"test.yml"}
