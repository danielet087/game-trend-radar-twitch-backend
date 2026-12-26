"""Database reads fail closed and retain observation-time merge rules."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import pytest
from radar_core.storage import primary, primary_store
from radar_core.storage.sql import StorageError
from radar_backend.adapters import database_inputs
from radar_backend.state import twitch_followers
from scripts import collection_guard, load_twitch_tracking
from tests import database as fixtures

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
SITE_JOBS = ("pages-deploy.yml", "radar-insights.yml", "radar-watchdog.yml")


def test_input_bundle_uses_one_snapshot_and_never_fabricates_git_commit(monkeypatch):
    head = {"revision": "db:7", "manifest_digest": "b" * 64, "generation": 7}
    payloads = {
        database_inputs.TRACKING: {"schema_version": 1, "updated_at": "2026-10-15T09:00:00Z", "games": {}},
        database_inputs.CATALOG: {"version": 2, "generated_at": "2026-10-15T09:00:00Z", "count": 0, "games": []},
        database_inputs.MAPPING: {"schema_version": 1, "updated_at": "2026-10-15T09:00:00Z", "games": {}},
        database_inputs.DISCOVERY: {"schema_version": 1, "updated_at": "2026-10-15T09:00:00Z", "games": {}},
    }
    calls = []
    def read(source, paths):
        calls.append((source, paths))
        return head, {p: json.dumps(v).encode() for p, v in payloads.items()}
    monkeypatch.setattr(primary, "read_files", read)
    result = load_twitch_tracking.load_published_inputs()
    assert len(calls) == 1
    assert "source_commit" not in result
    assert "_source_commit" not in result["steam_catalog"]
    assert result["source_snapshot"]["manifest_digest"] == "b" * 64
    assert result["steam_catalog"]["_source_snapshot"]["generation"] == 7


def test_database_input_errors_never_become_an_empty_state(monkeypatch):
    def unavailable(*args, **kwargs):
        raise StorageError("AUTHORIZATION_FAILED")
    monkeypatch.setattr(primary, "read_files", unavailable)
    with pytest.raises(StorageError, match="Storage operation"):
        load_twitch_tracking.load_published_inputs()
    monkeypatch.setattr(primary, "read_files", lambda *a, **kw: ({"generation": 1}, {}))
    with pytest.raises(StorageError) as failure: load_twitch_tracking.load_published_inputs()
    assert failure.value.code == "INVALID_TWITCH_DATABASE_INPUT"


def test_guard_reads_the_receipt_from_the_database_only(monkeypatch):
    receipt = {"schema_version": 1, "collection_complete": True}
    calls = []
    monkeypatch.setattr(primary, "read_json", lambda source, path: calls.append((source, path)) or receipt)
    assert collection_guard.load_published() == receipt
    assert calls == [(database_inputs.SOURCE, "data/twitch_collection_status.json")]
    # Nothing in the guard can read a Git revision or a raw GitHub URL any more.
    assert not {"subprocess", "urlopen", "Request", "HTTPError", "re"} & set(vars(collection_guard))


def test_follower_cache_database_error_propagates(monkeypatch):
    def unavailable(*args, **kwargs): raise StorageError("AUTHORIZATION_FAILED")
    monkeypatch.setattr(primary, "read_files", unavailable)
    with pytest.raises(StorageError): twitch_followers.load(json_module=json)
    # A busy database is the one exception: the collection starts with an empty cache.
    for code in sorted(twitch_followers.BUSY):
        def busy(*args, code=code, **kwargs): raise StorageError(code)
        monkeypatch.setattr(primary, "read_files", busy)
        with pytest.raises(twitch_followers.CacheUnavailable) as skipped: twitch_followers.load(json_module=json)
        assert isinstance(skipped.value, OSError) and skipped.value.code == code
    monkeypatch.setattr(primary, "read_files", lambda *a, **kw: ({"generation": 1}, {}))
    assert twitch_followers.load(json_module=json) == {"schema_version": 1, "followers": {}}
    monkeypatch.setattr(primary, "read_files", lambda *a, **kw: ({"generation": 1}, {twitch_followers.DATABASE_PATH: b"{}"}))
    with pytest.raises(StorageError) as invalid: twitch_followers.load(json_module=json)
    assert invalid.value.code == "INVALID_FOLLOWER_CACHE"


def test_without_database_credentials_nothing_falls_back_to_a_local_file(tmp_path, monkeypatch):
    """The follower cache, the inputs and the guard all stop; none of them reads the runner's disk."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache/twitch_followers.json").write_text('{"schema_version":1,"followers":{"1":{"total":9999}}}')
    for read in (lambda: twitch_followers.load(json_module=json),
                 lambda: twitch_followers.save({}, json_module=json),
                 load_twitch_tracking.load_published_inputs, collection_guard.load_published):
        with pytest.raises(StorageError) as unconfigured:
            read()
        assert unconfigured.value.code == "INVALID_CONFIG"


def test_cache_cas_retry_preserves_newer_concurrent_counts_and_other_channels(monkeypatch):
    now = datetime.now(timezone.utc)
    def row(count, age): return {"total": count, "observed_at": (now - timedelta(minutes=age)).isoformat()}
    current = {"1": row(2200, 1), "2": row(3200, 1), "expired": row(3, 1500)}
    reads, writes = [], []
    def read(*args, **kwargs):
        reads.append(1)
        return {"generation": len(reads)}, {twitch_followers.DATABASE_PATH: json.dumps({"schema_version": 1, "followers": current}).encode()}
    def write(source, files, **kwargs):
        writes.append((source, json.loads(files[twitch_followers.DATABASE_PATH]), kwargs))
        if len(writes) == 1: raise StorageError("STALE_GENERATION")
        return {"status": "committed"}
    monkeypatch.setattr(primary, "read_files", read)
    monkeypatch.setattr(primary, "write_files", write)
    assert twitch_followers.save({"1": row(2000, 5), "3": row(4000, 1)}, json_module=json)
    followers = writes[-1][1]["followers"]
    assert followers["1"]["total"] == 2200
    assert followers["2"]["total"] == 3200
    assert followers["3"]["total"] == 4000
    assert "expired" not in followers
    assert writes[0][2]["operation_id"] == writes[1][2]["operation_id"]
    assert writes[-1][2]["base_generation"] == 2
    assert writes[-1][2]["projection_required"] is False


def test_cache_conflicts_are_bounded_and_only_a_busy_database_skips_the_save(monkeypatch):
    monkeypatch.setattr(primary, "read_files", lambda *a, **kw: ({"generation": 1}, {}))
    calls, warnings = [], []
    def conflict(*a, **kw): calls.append(1); raise StorageError("STALE_GENERATION")
    monkeypatch.setattr(primary, "write_files", conflict)
    assert twitch_followers.save({}, json_module=json, warning=lambda *args: warnings.append(args)) is False
    assert len(calls) == 3 and warnings[0][1] == "STALE_GENERATION"
    # Any other database failure is not a cache warning: it still stops the collection.
    def refused(*a, **kw): raise StorageError("AUTHORIZATION_FAILED")
    monkeypatch.setattr(primary, "write_files", refused)
    with pytest.raises(StorageError) as failure: twitch_followers.save({}, json_module=json)
    assert failure.value.code == "AUTHORIZATION_FAILED"


def test_cache_round_trip_uses_a_real_database_and_has_no_git_delivery(follower_cache):
    assert twitch_followers.load(json_module=json)["followers"] == {}
    row = {"total": 3000, "observed_at": datetime.now(timezone.utc).isoformat()}
    assert twitch_followers.save({"123": row}, json_module=json)
    assert twitch_followers.load(json_module=json)["followers"] == {"123": row}
    assert fixtures.followers(follower_cache) == {"123": row}
    head, files = primary_store.read_files(follower_cache, twitch_followers.SOURCE)
    assert "data/twitch_release_dates.json" in files
    assert head["generation"] == 2


def workflow(name):
    return (WORKFLOWS / name).read_text()


@pytest.mark.parametrize("name", sorted(path.name for path in WORKFLOWS.glob("*.yml")))
def test_no_workflow_keeps_a_git_publication_switch_or_the_frontend_token(name):
    text = workflow(name)
    assert "FRONTEND_REPO_TOKEN" not in text and "RADAR_DATABASE" not in text
    assert "git_frontend_auth" not in text
    # Only the site's own jobs read its repository (tests/test_site_jobs.py).
    assert name in SITE_JOBS or "repository: danielet087/game-trend-radar\n" not in text


def steps(text):
    """Each step of a workflow as its own text block."""
    return re.split(r"\n      - ", text)[1:]


@pytest.mark.parametrize("name", ["collect.yml", "project-twitch-series.yml", "archive-twitch-history.yml",
                                  "collect-nintendo.yml"])
def test_offline_test_steps_cannot_reach_the_database(name):
    """A step that runs pytest never holds the Turso credentials, even if they are added to the job later."""
    tested = [step for step in steps(workflow(name)) if "python -m pytest" in step]
    assert tested
    for step in tested:
        assert "TURSO_DATABASE_URL: ''" in step and "TURSO_AUTH_TOKEN: ''" in step
        assert "secrets." not in step


def test_collection_workflow_needs_only_twitch_and_database_credentials():
    text = workflow("collect.yml")
    assert ('if [ -n "$TWITCH_CLIENT_ID" ] && [ -n "$TWITCH_CLIENT_SECRET" ] && [ -n "$TURSO_DATABASE_URL" ] '
            '&& [ -n "$TURSO_AUTH_TOKEN" ]; then') in text
    # Every step that reaches the database gets both credentials, and only those steps.
    for name in ("Recheck hourly publication", "Load consistent observation list", "Collect Twitch", "Publish to frontend"):
        step = next(step for step in steps(text) if step.startswith(f"name: {name}"))
        assert "TURSO_DATABASE_URL: ${{ secrets.TURSO_DATABASE_URL }}" in step
        assert "TURSO_AUTH_TOKEN: ${{ secrets.TURSO_AUTH_TOKEN }}" in step
    assert "actions/cache/" not in text and ".cache/twitch_followers.json" not in text
    # The failure notice names the step whose success means the hour was published.
    notice = re.search(r'completion-step: "([^"]+)"', text)[1]
    assert any(step.startswith(f"name: {notice}\n") for step in steps(text))


def test_archive_and_projection_workflows_read_the_database_without_a_frontend_checkout():
    archive = workflow("archive-twitch-history.yml")
    assert 'run: python -m scripts.archive_twitch_history --keep-days "$KEEP_DAYS"' in archive
    assert "--frontend" not in archive and "sparse-checkout" not in archive
    for text in (archive, workflow("project-twitch-series.yml")):
        assert "TURSO_DATABASE_URL: ${{ secrets.TURSO_DATABASE_URL }}" in text


def test_credential_expiry_checks_only_the_credentials_the_pipeline_still_uses():
    text = workflow("credential-expiry.yml")
    checked = [line.strip() for line in text.split("credentials: |\n", 1)[1].splitlines()]
    assert checked == ["turso TURSO_AUTH_TOKEN", "github FRONTEND_READ_TOKEN", "cloudflare CLOUDFLARE_API_TOKEN"]


def test_igdb_workflow_reads_and_publishes_only_the_database():
    text = workflow("collect-nintendo.yml")
    assert "TURSO_DATABASE_URL" in text and "TURSO_AUTH_TOKEN" in text
    assert "python -m scripts.load_state --output input/nintendo_master.json" in text


def test_the_hourly_launch_looks_hold_no_secret_and_share_their_cache_with_the_daily_collection():
    looks, daily = workflow("watch-nintendo-launches.yml"), workflow("collect-nintendo.yml")
    assert "secrets." not in looks and "TURSO" not in looks and "schedule:" not in looks
    assert "slot=${{ inputs.target_slot || 'manual' }}" in looks

    def caches(text, action):
        return {(re.search(r"path: (\S+)", step)[1], re.search(r"key: (nintendo-watch-\w+-)", step)[1])
                for step in steps(text) if f"actions/cache/{action}@" in step}
    names = {("nintendo/watch/list", "nintendo-watch-list-"), ("nintendo/watch/seen", "nintendo-watch-seen-")}
    # GitHub finds a cache only under the very path it was saved with.
    assert caches(looks, "restore") == caches(daily, "restore") == names
    assert caches(looks, "save") | caches(daily, "save") == names and not caches(looks, "save") & caches(daily, "save")
    for text in (looks, daily):
        for step in steps(text):
            if "actions/cache/restore@" in step:
                assert re.search(r"restore-keys: (\S+)", step)[1] == re.search(r"key: (nintendo-watch-\w+-)", step)[1]
        assert "watch/list/list.json" in text and "watch/seen/seen.json" in text
    # What an input holds reaches the shell only as an environment variable.
    assert "${{ inputs.probe }}" not in looks.split("run: |", 1)[1]
