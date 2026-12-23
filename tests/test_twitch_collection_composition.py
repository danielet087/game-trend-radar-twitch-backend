"""Exercise canonical collection and input wiring with temporary files and fake APIs."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests import database as fixtures

NOW = datetime(2026, 10, 9, 12, tzinfo=timezone.utc)
STAMP = "2026-10-09T12:00:00Z"


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


def dump(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def badge():
    return {
        "status": "new",
        "source": "twitch_directory_dom",
        "source_url": "https://www.twitch.tv/directory/category/game-1",
        "observed_at": "2026-10-09T11:00:00Z",
        "expires_at": "2026-10-10T11:00:00Z",
    }


def prior_tracking():
    from radar_backend.adapters.twitch_tracking import enroll_observation

    state = {"schema_version": 1, "updated_at": None, "games": {}}
    enroll_observation(
        state,
        {
            "game_id": "2",
            "game_name": "Outside directory",
            "viewer_count": 8000,
            "verification": badge(),
        },
        NOW,
    )
    return state


def test_formal_import_graph_runs_without_migrated_legacy_helpers():
    code = """
import importlib
import importlib.abc
import sys
blocked = {'collectors.twitch_candidates', 'collectors.twitch_audience',
           'collectors.twitch_tracking', 'collectors.twitch_newness',
           'collectors.twitch_live', 'scripts.load_twitch_tracking'}
class BlockMigrated(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in blocked:
            raise AssertionError('migrated legacy dependency: ' + fullname)
sys.meta_path.insert(0, BlockMigrated())
for name in ('radar_backend.jobs.collect_twitch', 'radar_backend.jobs.load_frontend_inputs',
             'radar_backend.adapters.frontend_inputs', 'radar_backend.publication.twitch',
             'scripts.update_twitch', 'scripts.store_twitch_snapshot',
             'scripts.reconcile_steam_metadata',
             'scripts.import_twitch_release_dates', 'scripts.probe_igdb_hypes'):
    importlib.import_module(name)
from radar_backend.jobs import collect_twitch, load_frontend_inputs
from radar_backend.adapters import twitch_candidates, frontend_inputs
assert collect_twitch.collect_twitch is twitch_candidates.collect_candidates
assert load_frontend_inputs.load_published_inputs is frontend_inputs.load_published_inputs
assert not blocked.intersection(sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


class FollowerResponse:
    status_code = 200

    def __init__(self, user_id):
        self.user_id = user_id

    def raise_for_status(self):
        pass

    def json(self):
        return {"total": 1001 if self.user_id == "101" else 1000}


class FakeClient:
    def __init__(self, *, incomplete=False):
        self.client_id, self.access_token = "fake-client", "fake-token"
        self.request_interval, self.timeout_seconds, self._last_request_at = 0, 20, 0
        self.session = self
        self.incomplete = incomplete
        self.calls = []

    def get(self, endpoint, *, params, **options):
        self.calls.append((endpoint, deepcopy(params), options))
        if endpoint.endswith("/channels/followers"):
            return FollowerResponse(params["broadcaster_id"])
        if endpoint == "games/top":
            return {
                "data": [
                    {"id": "1", "name": "Game 1", "igdb_id": "77"},
                    {"id": "509658", "name": "Just Chatting"},
                    {"id": "1", "name": "Game 1", "igdb_id": "77"},
                ],
                "pagination": {},
            }
        if endpoint == "games":
            return {"data": [], "pagination": {}}
        assert endpoint == "streams"
        if "language" in params:
            assert "game_id" not in params or params["language"] == ["zh", "zh-hk"]
            channels = [{"game_id": "1", "user_id": "101", "viewer_count": 9100, "type": "live",
                         "language": "zh-hk"}] if "game_id" in params else []
            return {"data": channels, "pagination": {}}
        game_id = params["game_id"]
        channels = [
            {
                "game_id": game_id,
                "user_id": user_id,
                "viewer_count": count,
                "type": "offline" if self.incomplete else "live",
                "language": "zh",
            }
            for user_id, count in [("101", 8000), ("102", 12), ("103", 9), ("101", 9000)]
        ]
        return {"data": channels if game_id == "1" else [], "pagination": {}}


@pytest.mark.parametrize("incomplete", [False, True])
def test_collection_job_uses_real_census_audience_tracking_and_writes_only_complete_output(
    tmp_path, monkeypatch, follower_cache, incomplete
):
    from radar_backend.adapters import twitch_candidates
    from radar_backend.domain.collection import CollectionInputs, CollectionRequest
    from radar_backend.jobs import collect_twitch
    from radar_backend.jobs.twitch import run_collection_job
    from radar_backend.state.json_snapshot import write_json
    from radar_core.publication import snapshot_revision

    registry, dates = tmp_path / "registry.json", tmp_path / "dates.json"
    dump(registry, {"schema_version": 1, "observations": {"1": badge()}})
    dump(dates, {"schema_version": 1, "records": {}})
    before_files = {path: path.read_bytes() for path in (registry, dates)}
    output = tmp_path / "result.json"
    request = CollectionRequest(
        **vars(
            collect_twitch.build_parser().parse_args(
                [
                    "--output",
                    str(output),
                    "--verification-registry",
                    str(registry),
                    "--release-dates",
                    str(dates),
                    "--no-release-hints",
                    "--target-slot",
                    STAMP,
                ]
            )
        )
    )
    tracking = prior_tracking()
    original_tracking = deepcopy(tracking)
    inputs = CollectionInputs(tracking_state=tracking)
    store = SimpleNamespace(load=lambda request: inputs)
    client = FakeClient(incomplete=incomplete)
    monkeypatch.setattr(twitch_candidates, "datetime", FrozenDateTime)
    fixtures.freeze_follower_clock(monkeypatch, NOW)
    collector = lambda **kwargs: collect_twitch.collect_twitch(
        **kwargs, client=client, now=NOW, monotonic=lambda: 0.0
    )
    reports = []
    if incomplete:
        with pytest.raises(twitch_candidates.IncompleteCollection, match="Non-live"):
            run_collection_job(
                request,
                {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "secret"},
                collector=collector,
                writer=write_json,
                input_store=store,
                reporter=lambda *args, **kwargs: reports.append(args),
            )
        assert not output.exists() and reports == []
        assert fixtures.followers(follower_cache) is None
    else:
        saved = run_collection_job(
            request,
            {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "secret"},
            collector=collector,
            writer=write_json,
            input_store=store,
            reporter=lambda *args, **kwargs: reports.append(args),
        )
        assert saved == output and len(reports) == 1
        payload = json.loads(output.read_text(encoding="utf-8"))
        assert payload["generated_at"] == payload["collection_started_at"] == STAMP
        assert payload["input_revision"] == snapshot_revision(
            {
                "tracking_state": original_tracking,
                "steam_catalog": None,
                "steam_mapping_state": None,
                "steam_discovery_state": None,
            }
        )
        assert payload["collection_schedule"]["target_slot"] == STAMP
        assert payload["coverage"]["collection_complete"] is True
        assert payload["coverage"]["chinese_discovery"]["status"] == "scanned"
        assert payload["coverage"]["tracked_outside_discovery_count"] == 1
        one = payload["candidate_games"][0]
        assert (one["viewer_count"], one["streamer_count"], one["median_viewer_count"]) == (
            9021,
            3,
            12,
        )
        assert one["duplicate_broadcasters_removed"] == 1
        assert one["filtered_audience"]["median_viewer_count"] == 9000
        assert one["filtered_audience"]["excluded_low_follower_count"] == 1
        assert one["filtered_audience"]["excluded_low_viewer_count"] == 1
        assert one["audience_regions"]["zh"]["viewer_count"] == 9100
        assert one["audience_regions"]["zh"]["filtered_audience"]["median_viewer_count"] == 9100
        # Its one qualified channel has 1,001 followers.
        assert one["filtered_audience"]["up_to_10000_followers"] == [1, 9000]
        assert one["audience_regions"]["zh"]["filtered_audience"]["up_to_10000_followers"] == [1, 9100]
        outside = payload["tracked_games"][1]
        assert outside["game_id"] == "2" and outside["viewer_count"] == 0
        assert outside["pagination_complete"] is True and outside["observation_status"] == "current"
        assert outside["median_viewer_count"] is None
        assert outside["audience_regions"]["zh"]["viewer_count"] == 0
        assert outside["audience_regions"]["zh"]["streamer_count"] == 0
        assert set(payload["tracking_state"]["games"]) == {"1", "2"}
        # The follower totals are one database document.
        cached = fixtures.followers(follower_cache)
        assert set(cached) == {"101", "102"}
        assert "fake-token" not in json.dumps(cached) + output.read_text()
        assert "job_result" not in payload
    assert tracking == original_tracking
    assert {path: path.read_bytes() for path in before_files} == before_files


def test_a_collection_finishes_while_the_daily_backup_holds_the_database(tmp_path, monkeypatch, follower_cache, caplog):
    """The follower cache waits for the lease, gives up and is skipped; the census is complete."""
    from radar_backend.adapters import twitch_candidates
    from radar_backend.domain.collection import CollectionInputs, CollectionRequest
    from radar_backend.jobs import collect_twitch
    from radar_backend.jobs.twitch import run_collection_job
    from radar_backend.state.json_snapshot import write_json

    registry, dates = tmp_path / "registry.json", tmp_path / "dates.json"
    dump(registry, {"schema_version": 1, "observations": {"1": badge()}})
    dump(dates, {"schema_version": 1, "records": {}})
    output = tmp_path / "result.json"
    request = CollectionRequest(**vars(collect_twitch.build_parser().parse_args([
        "--output", str(output), "--verification-registry", str(registry), "--release-dates", str(dates),
        "--no-release-hints", "--target-slot", STAMP])))
    store = SimpleNamespace(load=lambda request: CollectionInputs(tracking_state=prior_tracking()))
    client = FakeClient()
    monkeypatch.setattr(twitch_candidates, "datetime", FrozenDateTime)
    fixtures.freeze_follower_clock(monkeypatch, NOW)
    backup = fixtures.BackupHoldsLease(follower_cache)
    saved = run_collection_job(
        request, {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "secret"},
        collector=lambda **kwargs: collect_twitch.collect_twitch(**kwargs, client=client, now=NOW, monotonic=lambda: 0.0),
        writer=write_json, input_store=store, reporter=lambda *args, **kwargs: None,
    )
    payload = json.loads(saved.read_text(encoding="utf-8"))
    assert payload["coverage"]["collection_complete"] is True
    audience = payload["coverage"]["filtered_audience"]
    assert audience["cache_saved"] is False and audience["follower_lookup_calls"] == 2
    one = payload["candidate_games"][0]
    assert (one["viewer_count"], one["filtered_audience"]["median_viewer_count"]) == (9021, 9000)
    # It waited for the lease twice, once to read the cache and once to save it, and gave up both times.
    assert backup.waited == 2 * 180
    assert "Follower cache unavailable or invalid" in caplog.text
    assert "Follower cache not saved: the database was busy (LEASE_BUSY)" in caplog.text
    backup.release()
    assert fixtures.followers(follower_cache) is None


def test_canonical_frontend_inputs_come_from_one_database_snapshot(database, monkeypatch):
    from radar_backend.adapters import database_inputs, frontend_inputs
    from radar_core.storage import primary

    documents = {
        database_inputs.TRACKING: prior_tracking(),
        database_inputs.CATALOG: {"version": 2, "count": 0, "games": [], "generated_at": STAMP},
        database_inputs.MAPPING: {"schema_version": 1, "updated_at": None, "games": {}},
        database_inputs.DISCOVERY: {"schema_version": 1, "updated_at": None, "games": {}},
    }
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **documents})
    reads, read_files = [], primary.read_files

    def traced(source, paths, **options):
        reads.append((source, list(paths), options))
        return read_files(source, paths, **options)

    monkeypatch.setattr(primary, "read_files", traced)
    monkeypatch.setattr(database_inputs, "datetime", FrozenDateTime)
    before = deepcopy(documents)
    bundle = frontend_inputs.load_published_inputs()
    head = fixtures.head(database)
    assert bundle["source_snapshot"] == bundle["steam_catalog"]["_source_snapshot"]
    assert bundle["source_snapshot"]["manifest_digest"] == head["manifest_digest"]
    assert bundle["tracking_state"] == documents[database_inputs.TRACKING]
    assert (
        bundle["steam_mapping_state"]
        == bundle["steam_discovery_state"]
        == {"schema_version": 1, "updated_at": None, "games": {}}
    )
    # One read returns all four inputs and the optional store facts (absent here).
    assert reads == [(fixtures.FRONTEND, [
        database_inputs.TRACKING,
        database_inputs.CATALOG,
        database_inputs.MAPPING,
        database_inputs.DISCOVERY,
        "data/store_facts.json",
    ], {})]
    assert documents == before
