"""Offline publication proofs against the database, as the hourly job writes it."""
from copy import deepcopy
import itertools
import json
import subprocess
import sys

import pytest

from radar_core.publication import PublicationError, SubprocessGitRepository, snapshot_revision
from radar_core.storage import primary
from radar_core.storage import workspace as workspace_module
from radar_core.storage.sql import StorageError
from radar_core.storage.workspace import DatabaseWorkspace
from radar_backend.application.collect_twitch import collect_observations
from radar_backend.domain.collection import CollectionInputs, TwitchCredentials
from radar_backend.jobs import publish_twitch
from radar_backend.publication.twitch import (
    freeze_snapshot, input_revision, merge_frozen_snapshot, publish_snapshot,
)
from radar_backend.state import twitch_views_store as views
from scripts.store_twitch_snapshot import store_snapshot
from tests import database as fixtures
from tests.test_backend_layers import MemoryInputs, request
from tests.test_steam_twitch_pipeline import mapping_state
from tests.test_twitch_history import scheduled_snapshot
from tests.test_twitch_steam_discovery_pipeline import discovery_state
from tests.test_twitch_tracking_storage import tracking_state

LIVE, STATUS = "data/twitch_live.json", "data/twitch_collection_status.json"
TRACKING, MAPPING, DISCOVERY = (
    "data/twitch_tracking.json", "data/twitch_steam_mapping.json", "data/twitch_steam_discovery.json")
DAY = "data/twitch_history/2026-09-29.json"
FRONTEND_DOCUMENTS = {LIVE, STATUS, TRACKING, MAPPING, DISCOVERY}
VIEW_DOCUMENTS = {
    DAY, "data/twitch_history_close/2026-09-29.json", "data/twitch_series/index.json",
    "data/twitch_series/1/2026-09.json", "data/twitch_series/1/2026-09-heat.json",
}


def durable_payload():
    payload = scheduled_snapshot()
    payload["input_revision"] = snapshot_revision({"inputs": "one frozen collection input bundle"})
    payload["tracking_state"] = tracking_state()
    payload["steam_mapping_state"] = mapping_state()
    # Production collectors already carry these independent metadata fields.
    # Legacy state may legitimately receive its existing one-time migration.
    payload["tracking_state"]["games"]["1"]["steam_matches"] = []
    payload["steam_mapping_state"]["games"]["100"]["metadata_updated_at"] = payload["steam_mapping_state"]["updated_at"]
    payload["steam_discovery_state"] = discovery_state()
    return payload


def later_payload():
    """A census two hours after durable_payload's, tracking a second game."""
    payload = scheduled_snapshot("2026-09-28T18:05:00Z", "2026-09-28T18:25:00Z",
                                 target="2026-09-28T18:00:00Z", run_id="102", viewers=12000)
    payload["input_revision"] = snapshot_revision({"input": "new"})
    payload["tracking_state"] = tracking_state("2", at="2026-09-28T18:25:00Z")
    return payload


def heads(database):
    return {source: fixtures.head(database, source)["manifest_digest"]
            for source in (fixtures.FRONTEND, fixtures.VIEWS)}


def contended(database, *, times=None):
    """A workspace that meets another collector's commit before each of its first ``times`` commits."""
    writes = itertools.count(2)

    class Contended(DatabaseWorkspace):
        attempts = 0

        def stage_commit(self, paths, message):
            self.attempts += 1
            if times is None or self.attempts <= times:
                fixtures.commit(database, {fixtures.CATALOG: {"version": next(writes)}})
            return super().stage_commit(paths, message)

    return Contended


def test_one_commit_holds_census_state_and_bound_receipt_and_the_views_go_to_their_source(production, tmp_path):
    source = durable_payload()
    before = deepcopy(source)
    receipt = publish_snapshot(source, fixtures.workspace(tmp_path))
    assert source == before
    head = fixtures.head(production)
    assert receipt.published_revision == head["manifest_digest"] and head["generation"] == 2
    assert receipt.target_ref == "refs/heads/main" and receipt.changed is True and receipt.attempts == 1
    assert receipt.input_revision == source["input_revision"]
    assert receipt.payload_revision == snapshot_revision(source)
    assert fixtures.last_change(production) == FRONTEND_DOCUMENTS
    assert fixtures.last_change(production, fixtures.VIEWS) == VIEW_DOCUMENTS
    # Since the move no view is a frontend document, and nothing waits for a Git push.
    assert not any(views.is_view(path) for path in head["manifest"])
    assert production.execute("SELECT DISTINCT delivery_target FROM radar_operations") == [
        {"delivery_target": "database_only"}]
    status = fixtures.stored_json(production, STATUS)
    assert status["collection_complete"] is True
    assert status["target_slot"] == source["collection_schedule"]["target_slot"]
    assert status["input_revision"] == receipt.input_revision
    assert status["input_kind"] == "collection_inputs"
    assert status["payload_revision"] == receipt.payload_revision
    assert "published_revision" not in status
    latest = fixtures.stored_json(production, LIVE)
    # The registries are published once, in their own files of the same commit.
    assert not {"tracking_state", "steam_mapping_state"}.intersection(latest)
    assert set(fixtures.stored_json(production, TRACKING)["games"]) == set(source["tracking_state"]["games"])
    assert set(fixtures.stored_json(production, MAPPING)["games"]) == set(source["steam_mapping_state"]["games"])
    assert latest["steam_discovery_state"] == fixtures.stored_json(production, DISCOVERY)
    assert fixtures.stored(production)[fixtures.CATALOG] == fixtures.FRONTEND_SEED[fixtures.CATALOG]
    assert fixtures.stored_json(production, DAY, fixtures.VIEWS)["date"] == "2026-09-29"


def test_before_the_move_the_views_are_published_with_the_census_and_mirrored(mirror, tmp_path, capsys):
    receipt = publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    assert receipt.published_revision == fixtures.head(mirror)["manifest_digest"]
    assert fixtures.last_change(mirror) == FRONTEND_DOCUMENTS | VIEW_DOCUMENTS
    published = {path: raw for path, raw in fixtures.stored(mirror).items() if views.is_view(path)}
    assert set(published) == VIEW_DOCUMENTS and fixtures.stored(mirror, fixtures.VIEWS) == published
    assert "TWITCH_VIEWS mirror status=written" in capsys.readouterr().out


def test_a_repeated_batch_is_one_operation_at_the_same_revision(production, tmp_path):
    source = durable_payload()
    first = publish_snapshot(source, fixtures.workspace(tmp_path))
    after = heads(production)
    second = publish_snapshot(source, fixtures.workspace(tmp_path))
    assert (first.changed, second.changed) == (True, False)
    assert second.published_revision == first.published_revision == after[fixtures.FRONTEND]
    assert heads(production) == after
    assert fixtures.head(production)["generation"] == 2


def test_late_publication_preserves_newest_latest_receipt_and_foreign_history(production, tmp_path):
    newer = later_payload()
    publish_snapshot(newer, fixtures.workspace(tmp_path))
    before = fixtures.stored(production)
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    after = fixtures.stored(production)
    assert after[LIVE] == before[LIVE] and after[STATUS] == before[STATUS]
    history = fixtures.stored_json(production, DAY, fixtures.VIEWS)
    assert set(history["hours"]) == {"2026-09-28T16:00:00Z", "2026-09-28T18:00:00Z"}
    tracking = fixtures.stored_json(production, TRACKING)
    assert set(tracking["games"]) == {"1", "2"}
    assert tracking["updated_at"] == newer["generated_at"]


@pytest.mark.parametrize("stage", ["production", "mirror"])
def test_a_concurrent_writer_makes_the_same_frozen_source_merge_into_the_freshest_documents(
    request, tmp_path, stage,
):
    database = request.getfixturevalue(stage)
    source = durable_payload()
    frozen_revision = snapshot_revision(source)
    newer_tracking = tracking_state("2", at="2026-09-28T18:25:00Z")

    class Raced(DatabaseWorkspace):
        raced = False

        def stage_commit(self, paths, message):
            if not self.raced:
                self.raced = True
                fixtures.commit(database, {fixtures.CATALOG: {"version": 2}, TRACKING: newer_tracking})
            return super().stage_commit(paths, message)

    receipt = publish_snapshot(source, fixtures.workspace(tmp_path, Raced))
    assert receipt.attempts == 2
    assert receipt.payload_revision == frozen_revision == snapshot_revision(source)
    assert receipt.published_revision == fixtures.head(database)["manifest_digest"]
    assert fixtures.stored_json(database, fixtures.CATALOG) == {"version": 2}
    assert set(fixtures.stored_json(database, TRACKING)["games"]) == {"1", "2"}
    assert fixtures.stored_json(database, LIVE)["candidate_games"] == source["candidate_games"]
    assert len(fixtures.stored_json(database, DAY, fixtures.VIEWS)["hours"]) == 1


def test_endless_contention_never_publishes_a_receipt(production, tmp_path):
    with pytest.raises(PublicationError, match="not acknowledged after 3 attempts"):
        publish_snapshot(durable_payload(), fixtures.workspace(tmp_path, contended(production)), max_attempts=3)
    head = fixtures.head(production)
    assert head["generation"] == 4  # only the three competing writes
    assert not FRONTEND_DOCUMENTS & set(head["manifest"])


def test_legacy_revision_is_explicit_and_does_not_claim_collection_inputs(mirror, tmp_path):
    source = scheduled_snapshot()
    payload_hash = snapshot_revision(source)
    revision = input_revision(source)
    assert revision == snapshot_revision(source)
    merge_frozen_snapshot(source, tmp_path, source_revision=revision, payload_revision=payload_hash)
    receipt = json.loads((tmp_path / STATUS).read_text())
    assert receipt["input_kind"] == "legacy_collected_snapshot"
    assert receipt["input_revision"] == revision


def test_recovery_snapshot_is_read_once_before_destination_retry(mirror, tmp_path):
    source = tmp_path / "source.json"
    source.write_text(json.dumps(durable_payload()))
    frozen = freeze_snapshot(source)
    source.write_text("{invalid replacement")
    merge_frozen_snapshot(frozen, tmp_path / "frontend", source_revision=input_revision(frozen),
                          payload_revision=snapshot_revision(frozen))
    saved = json.loads((tmp_path / "frontend" / LIVE).read_text())
    assert saved["candidate_games"] == frozen["candidate_games"]
    assert source.read_text() == "{invalid replacement"


@pytest.mark.parametrize("revision", [None, "", "G" * 64, "a" * 40, 1])
def test_malformed_explicit_input_revision_stops_before_repository_io(revision):
    payload = durable_payload()
    payload["input_revision"] = revision

    class NoStore:
        def __getattr__(self, key):
            pytest.fail("invalid source must stop before any database IO")

    with pytest.raises(ValueError):
        publish_snapshot(payload, NoStore())


def test_input_revision_records_inputs_before_collector_can_mutate_them():
    bundle = CollectionInputs({"initial": "tracking"}, {"initial": "catalog"},
                              {"initial": "mapping"}, {"initial": "discovery"})
    expected = snapshot_revision({
        "tracking_state": bundle.tracking_state, "steam_catalog": bundle.steam_catalog,
        "steam_mapping_state": bundle.steam_mapping_state,
        "steam_discovery_state": bundle.steam_discovery_state,
    })
    def collector(**kwargs):
        kwargs["tracking_state"]["initial"] = "mutated during collection"
        return {"real_observation": True}
    result = collect_observations(request(), TwitchCredentials("fixture", "fixture"),
                                  input_store=MemoryInputs(bundle), collector=collector)
    assert result["input_revision"] == expected
    assert "job_result" not in result


@pytest.fixture
def no_database(monkeypatch):
    monkeypatch.setattr(primary, "client", lambda: pytest.fail("an invalid source must stop before the database"))


def test_failed_recovery_does_not_upload_a_previous_success_receipt(tmp_path, no_database):
    source, receipt = tmp_path / "twitch_live.json", tmp_path / "twitch_publication.json"
    source.write_text("{broken observation")
    receipt.write_text('{"published_revision": "old successful artifact"}')
    with pytest.raises(ValueError):
        publish_twitch.run_publication_job(source, {})
    assert not receipt.exists()
    assert source.read_text() == "{broken observation"


def test_publication_receipt_cannot_overwrite_its_frozen_source(tmp_path, no_database):
    source = tmp_path / "source.json"
    raw = json.dumps(durable_payload())
    source.write_text(raw)
    with pytest.raises(ValueError, match="must not replace"):
        publish_twitch.run_publication_job(source, {}, receipt_output=source)
    assert source.read_text() == raw


@pytest.mark.parametrize("raw", [
    '{"coverage": {"collection_complete": false, "collection_complete": true}}',
    '{"unknown_metric": NaN}', '{"unknown_metric": Infinity}', 'null', '[]',
])
def test_ambiguous_or_nonfinite_source_stops_before_the_database(tmp_path, no_database, raw):
    source = tmp_path / "twitch_live.json"
    source.write_text(raw)
    with pytest.raises(ValueError):
        publish_twitch.run_publication_job(source, {})
    assert not (tmp_path / "twitch_publication.json").exists()


def test_same_clock_conflicting_census_cannot_relabel_published_receipt(production, tmp_path):
    original = durable_payload()
    publish_snapshot(original, fixtures.workspace(tmp_path))
    before, status_before = heads(production), fixtures.stored(production)[STATUS]
    conflicting = durable_payload()
    conflicting["candidate_games"][0]["viewer_count"] += 1
    conflicting["input_revision"] = snapshot_revision({"different_input": True})
    with pytest.raises(ValueError, match="Conflicting Twitch census"):
        publish_snapshot(conflicting, fixtures.workspace(tmp_path))
    assert heads(production) == before
    assert fixtures.stored(production)[STATUS] == status_before
    assert fixtures.stored_json(production, LIVE)["candidate_games"] == original["candidate_games"]


def test_the_job_writes_its_receipt_only_after_the_database_accepted_the_commit(production, tmp_path, capsys):
    source = tmp_path / "twitch_live.json"
    source.write_text(json.dumps(durable_payload()))
    result = publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    assert result == json.loads((tmp_path / "twitch_publication.json").read_text())
    assert result["published_revision"] == fixtures.head(production)["manifest_digest"]
    assert result["input_kind"] == "collection_inputs" and result["attempts"] == 1
    assert result["job_result"]["successful"] is True
    assert result["job_result"]["target_slot"] == "2026-09-28T16:00:00Z"
    assert f"Published Twitch snapshot to the database at {result['published_revision']}." in capsys.readouterr().out
    # The temporary workspace is gone; only the collected file and its receipt remain.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["twitch_live.json", "twitch_publication.json"]


def test_job_contention_leaves_source_and_database_intact_without_old_artifact(production, tmp_path, monkeypatch):
    source = tmp_path / "twitch_live.json"
    raw = json.dumps(durable_payload())
    source.write_text(raw)
    artifact = tmp_path / "twitch_publication.json"
    artifact.write_text('{"published_revision": "old successful artifact"}')
    monkeypatch.setattr(workspace_module, "DatabaseWorkspace", contended(production))
    with pytest.raises(PublicationError, match="not acknowledged after 5 attempts"):
        publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    assert not artifact.exists()
    assert source.read_text() == raw
    head = fixtures.head(production)
    assert head["generation"] == 6 and not FRONTEND_DOCUMENTS & set(head["manifest"])


def test_a_retried_job_reports_the_attempt_that_succeeded(production, tmp_path, monkeypatch, capsys):
    source = tmp_path / "twitch_live.json"
    source.write_text(json.dumps(durable_payload()))
    monkeypatch.setattr(workspace_module, "DatabaseWorkspace", contended(production, times=1))
    result = publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    assert result["attempts"] == 2
    assert "attempt 2 succeeded on the latest snapshot" in capsys.readouterr().out
    assert fixtures.stored_json(production, fixtures.CATALOG) == {"version": 2}


def test_the_job_waits_out_the_daily_backup_and_publishes(production, tmp_path, capsys):
    """2026-12-03 03:16～03:27 Taipei: the daily backup held the database's lease about ten minutes."""
    source = tmp_path / "twitch_live.json"
    source.write_text(json.dumps(durable_payload()))
    backup = fixtures.BackupHoldsLease(production, minutes=4)
    result = publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    output = capsys.readouterr().out
    assert "::warning::The database was busy (LEASE_BUSY); publishing the same snapshot again (attempt 2 of 3)." in output
    assert "attempt 3" not in output and 240 <= backup.waited < 360
    assert result["published_revision"] == fixtures.head(production)["manifest_digest"]
    assert json.loads((tmp_path / "twitch_publication.json").read_text()) == result
    assert fixtures.last_change(production) == FRONTEND_DOCUMENTS
    assert sorted(path.name for path in tmp_path.iterdir()) == ["twitch_live.json", "twitch_publication.json"]


def test_a_lease_held_past_three_attempts_stops_the_job_without_a_receipt(production, tmp_path, capsys, monkeypatch):
    source = tmp_path / "twitch_live.json"
    raw = json.dumps(durable_payload())
    source.write_text(raw)
    before = heads(production)
    backup = fixtures.BackupHoldsLease(production)
    with pytest.raises(StorageError) as busy:
        publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    assert busy.value.code == "LEASE_BUSY" and backup.waited == 3 * 180
    assert capsys.readouterr().out.count("::warning::The database was busy (LEASE_BUSY)") == 2
    assert not (tmp_path / "twitch_publication.json").exists() and source.read_text() == raw
    backup.release()
    assert heads(production) == before
    # The command reports the code, as for any other storage failure.
    backup = fixtures.BackupHoldsLease(production)
    monkeypatch.setattr(sys, "argv", ["publish", str(source)])
    with pytest.raises(SystemExit, match=r"Twitch publication failed \(StorageError LEASE_BUSY\)"):
        publish_twitch.main()


def test_other_database_errors_are_not_published_again(production, tmp_path, monkeypatch):
    source = tmp_path / "twitch_live.json"
    source.write_text(json.dumps(durable_payload()))
    fixtures.commit(production, {TRACKING: b'{"schema_version": 1, "games": {}, "games": {}}'})
    attempts = []

    class Counted(DatabaseWorkspace):
        def __init__(self, *args, **kwargs):
            attempts.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(workspace_module, "DatabaseWorkspace", Counted)
    with pytest.raises(StorageError) as invalid:
        publish_twitch.run_publication_job(source, {"RUNNER_TEMP": str(tmp_path)})
    assert invalid.value.code == "INVALID_SOURCE_JSON" and attempts == [1]


@pytest.mark.parametrize("error,kind", [
    (StorageError("LEASE_BUSY", "token-must-not-appear"), "StorageError LEASE_BUSY"),
    (PublicationError("token-must-not-appear"), "PublicationError"),
    (ValueError("token-must-not-appear"), "ValueError"),
])
def test_the_command_names_the_failure_without_its_message(tmp_path, monkeypatch, error, kind):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(publish_twitch, "run_publication_job", fail)
    monkeypatch.setattr(sys, "argv", ["publish", str(tmp_path / "twitch_live.json")])
    with pytest.raises(SystemExit) as stopped:
        publish_twitch.main()
    assert str(stopped.value) == f"Twitch publication failed ({kind}); collected JSON remains unchanged."
    assert stopped.value.__suppress_context__ is True


def corrupt(raw, invalid_member):
    return raw.decode().rstrip()[:-1].encode() + b"," + invalid_member.encode() + b"}\n"


INVALID_MEMBERS = ['"ambiguous": 0, "ambiguous": 1', '"unknown_metric": NaN', '"unknown_metric": 1e999']


@pytest.mark.parametrize("owned_path", [LIVE, DAY, STATUS, TRACKING, MAPPING, DISCOVERY])
@pytest.mark.parametrize("invalid_member", INVALID_MEMBERS)
def test_ambiguous_destination_json_never_gets_overwritten_or_acknowledged(
    production, tmp_path, owned_path, invalid_member,
):
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    source = fixtures.VIEWS if views.is_view(owned_path) else fixtures.FRONTEND
    damaged = corrupt(fixtures.stored(production, source)[owned_path], invalid_member)
    fixtures.commit(production, {owned_path: damaged}, source=source)
    before = heads(production)
    # A later source would normally rewrite latest/status/state/history. A
    # frontend document is refused when the snapshot is read; a view is caught
    # by the preflight before the merge can clean it.
    incoming = scheduled_snapshot("2026-09-28T18:05:00Z", "2026-09-28T18:25:00Z",
                                  target="2026-09-28T18:00:00Z", run_id="102")
    bundle = durable_payload()
    for key in ("tracking_state", "steam_mapping_state", "steam_discovery_state"):
        incoming[key] = bundle[key]
    with pytest.raises(ValueError if source == fixtures.VIEWS else StorageError) as refused:
        publish_snapshot(incoming, fixtures.workspace(tmp_path))
    if source == fixtures.FRONTEND:
        assert refused.value.code == "INVALID_SOURCE_JSON"
    assert heads(production) == before
    assert fixtures.stored(production, source)[owned_path] == damaged


@pytest.mark.parametrize("owned_path", [LIVE, DAY, STATUS, TRACKING, MAPPING, DISCOVERY])
@pytest.mark.parametrize("invalid_member", INVALID_MEMBERS)
def test_the_merge_preflight_rejects_ambiguous_json_in_its_folder(mirror, tmp_path, owned_path, invalid_member):
    newer = durable_payload()
    merge_frozen_snapshot(newer, tmp_path, source_revision=input_revision(newer),
                          payload_revision=snapshot_revision(newer))
    damaged = corrupt((tmp_path / owned_path).read_bytes(), invalid_member)
    (tmp_path / owned_path).write_bytes(damaged)
    files = {path: path.read_bytes() for path in tmp_path.rglob("*.json")}
    incoming = later_payload()
    with pytest.raises(ValueError):
        merge_frozen_snapshot(incoming, tmp_path, source_revision=input_revision(incoming),
                              payload_revision=snapshot_revision(incoming))
    assert {path: path.read_bytes() for path in tmp_path.rglob("*.json")} == files


def test_duplicate_history_hours_cannot_delete_a_newer_saved_observation(production, tmp_path):
    newer = scheduled_snapshot("2026-09-28T17:05:00Z", "2026-09-28T17:25:00Z",
                               target="2026-09-28T17:00:00Z", run_id="102")
    history_path = store_snapshot(newer, tmp_path / "day")
    raw = (tmp_path / "day" / history_path).read_text().rstrip()
    # The duplicate empty object formerly made a plain JSON loader erase the
    # already saved 17:00 census while accepting a newly collected 16:00 hour.
    damaged = (raw[:-1] + ', "hours": {}}\n').encode()
    fixtures.commit(production, {history_path: damaged}, source=fixtures.VIEWS)
    before = heads(production)
    with pytest.raises(ValueError, match="duplicate keys"):
        publish_snapshot(scheduled_snapshot(), fixtures.workspace(tmp_path))
    assert heads(production) == before
    assert fixtures.stored(production, fixtures.VIEWS)[history_path] == damaged
    assert b'"2026-09-28T17:00:00Z"' in damaged


def test_corrupt_history_outside_incoming_day_stops_before_any_rewrite(production, tmp_path):
    fixtures.commit(production, {"data/twitch_history/2026-09-25.json": b'{"hours": {"older": true}, "hours": {}}\n'},
                    source=fixtures.VIEWS)
    before = heads(production)
    with pytest.raises(ValueError, match="duplicate keys"):
        publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    assert heads(production) == before
    assert STATUS not in fixtures.head(production)["manifest"]


def test_owned_json_symlink_is_rejected_before_merge_can_write_outside(tmp_path):
    frontend = tmp_path / "frontend"
    (frontend / "data").mkdir(parents=True)
    outside = tmp_path / "outside.json"
    raw = json.dumps(scheduled_snapshot())
    outside.write_text(raw)
    (frontend / LIVE).symlink_to(outside)
    payload = durable_payload()
    with pytest.raises(ValueError, match="symlinks"):
        merge_frozen_snapshot(payload, frontend, source_revision=input_revision(payload),
                              payload_revision=snapshot_revision(payload))
    assert outside.read_text() == raw
    assert not (frontend / STATUS).exists()


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                   cwd=cwd, check=True, capture_output=True)


def compare_publishers(root, monkeypatch, seed, steps):
    """Run the same publications through the old publisher and the new one.

    Until 2026-12-03 every job published through a fresh clone of the frontend
    repository (code only since 11-25) bridged to the database; now through a
    DatabaseWorkspace. Each step receives a function that makes its repository.
    Two identically seeded databases must end with the same commits in both
    sources. Returns the receipts each publisher gave, as dictionaries.
    """
    remote, code = root / "remote.git", root / "code"
    git(root, "init", "--bare", "--initial-branch=main", str(remote))
    git(root, "init", "--initial-branch=main", str(code))
    (code / "README.md").write_text("application code only\n")
    git(code, "add", ".")
    git(code, "commit", "-m", "initial")
    git(code, "push", str(remote), "HEAD:main")
    through_git, through_workspace = fixtures.new_database(), fixtures.new_database()
    seed(through_git)
    seed(through_workspace)
    current, clones = {}, itertools.count(1)
    monkeypatch.setattr(primary, "client", lambda: current["database"])

    def bridged_clone():
        checkout = root / f"checkout-{next(clones)}"
        git(root, "clone", str(remote), str(checkout))
        return SubprocessGitRepository(checkout, disposable_checkout=True,
                                       primary=primary.GitPrimary(fixtures.FRONTEND, through_git))

    current["database"] = through_git
    old = [step(bridged_clone).to_dict() for step in steps]
    current["database"] = through_workspace
    new = [step(lambda: fixtures.workspace(root)).to_dict() for step in steps]
    for source in (fixtures.FRONTEND, fixtures.VIEWS):
        assert fixtures.commits(through_git, source) == fixtures.commits(through_workspace, source)
    generation = fixtures.head(through_workspace)["generation"]
    through_git.close()
    through_workspace.close()
    return old, new, generation


@pytest.mark.parametrize("seed", [fixtures.seed_production, fixtures.seed_mirror], ids=["after-the-move", "before-the-move"])
def test_the_database_workspace_writes_what_the_git_publisher_wrote(tmp_path, monkeypatch, seed):
    """Both publishers leave the same commits in both sources, hour after hour."""
    batches = [durable_payload(), later_payload(), durable_payload()]
    old, new, generation = compare_publishers(tmp_path, monkeypatch, seed, [
        lambda repository, batch=batch: publish_snapshot(deepcopy(batch), repository()) for batch in batches])
    assert old[:2] == new[:2] and all(receipt["changed"] for receipt in new[:2])
    # The third batch repeats the first and writes nothing. The bridge reported
    # whether its checkout received files; the workspace reports whether the
    # source changed. Everything else in the receipt is the same.
    assert new[2]["changed"] is False
    assert {**old[2], "changed": False} == new[2]
    assert generation == 3  # two commits after the seed
