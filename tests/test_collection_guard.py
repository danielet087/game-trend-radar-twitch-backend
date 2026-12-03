from datetime import datetime, timezone
import json

import pytest

from radar_core.storage.sql import StorageError
from scripts import collection_guard as guard
from tests import database as fixtures

NOW = datetime(2026, 9, 30, 0, 35, tzinfo=timezone.utc)
SLOT = "2026-09-30T00:00:00Z"


def receipt(**changes):
    return {
        "schema_version": 1, "observed_slot": SLOT, "target_slot": SLOT,
        "collection_started_at": "2026-09-30T00:05:00Z",
        "completed_at": "2026-09-30T00:30:00Z", "generated_at": "2026-09-30T00:30:00Z",
        "collection_complete": True, **changes,
    }


def test_duplicate_after_waiting_for_concurrency_is_skipped():
    decision = guard.decide(now=NOW, receipt=receipt(), requested_slot=SLOT, source="cloudflare")
    assert decision["should_collect"] is False
    assert decision["reason"] == "already_published"


def test_empty_first_run_and_old_data_collect_current_slot():
    assert guard.decide(now=NOW)["should_collect"] is True
    old = receipt(observed_slot="2026-09-29T23:00:00Z", target_slot="2026-09-29T23:00:00Z",
                  collection_started_at="2026-09-29T23:55:00Z")
    # Finishing in this hour does not count as sampling this hour.
    assert guard.decide(now=NOW, receipt=old)["should_collect"] is True


@pytest.mark.parametrize("target", ["2026-09-29T23:00:00Z", "2026-09-30T01:00:00Z"])
def test_stale_or_future_dispatch_does_not_backfill_live_data(target):
    result = guard.decide(now=NOW, requested_slot=target, source="cloudflare")
    assert result["should_collect"] is False
    assert result["reason"] == "stale_or_future_slot"


@pytest.mark.parametrize("target", ["2026-09-30T00:01:00Z", "2026-09-30T00:00:00", "2026-09-30T08:00:00+08:00", "bad\nshould_collect=true"])
def test_invalid_requested_slot_is_rejected(target):
    with pytest.raises(ValueError):
        guard.decide(now=NOW, requested_slot=target)


def test_force_is_explicit_manual_only():
    assert guard.decide(now=NOW, receipt=receipt(), force=True)["should_collect"] is True
    for source in ("cloudflare", "schedule"):
        with pytest.raises(ValueError):
            guard.decide(now=NOW, receipt=receipt(), requested_slot=SLOT, source=source, force=True)
    with pytest.raises(ValueError):
        guard.decide(now=NOW, source="cloudflare")


@pytest.mark.parametrize("changes", [
    {"schema_version": 0}, {"collection_complete": False},
    {"observed_slot": "2026-09-29T23:00:00Z"},
    {"target_slot": "2026-09-30T01:00:00Z"},
    {"collection_started_at": "2026-09-30T00:31:00Z"},
    {"completed_at": "2026-09-30T00:36:00Z", "generated_at": "2026-09-30T00:36:00Z"},
    {"completed_at": "2026-09-30T00:30:00"},
    {"generated_at": "2026-09-30T00:29:00Z"},
])
def test_invalid_receipt_fails_closed(changes):
    with pytest.raises(ValueError):
        guard.decide(now=NOW, receipt=receipt(**changes))


def test_reader_returns_the_receipt_of_the_newest_database_commit(database):
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, "data/twitch_collection_status.json": receipt()})
    assert guard.load_published() == receipt()
    newer = receipt(collection_started_at="2026-09-30T00:06:00Z")
    fixtures.commit(database, {"data/twitch_collection_status.json": newer})
    assert guard.load_published() == newer


def test_a_missing_or_unreadable_receipt_is_not_treated_as_no_data(database):
    # The source was never activated.
    with pytest.raises(StorageError) as inactive:
        guard.load_published()
    assert inactive.value.code == "PRIMARY_NOT_ACTIVE"
    # The source holds no receipt: the hourly job has published one every hour since 2026-09.
    fixtures.seed(database, fixtures.FRONTEND, fixtures.FRONTEND_SEED)
    with pytest.raises(StorageError) as missing:
        guard.load_published()
    assert missing.value.code == "FILE_NOT_FOUND"
    # The stored receipt is not valid JSON.
    fixtures.commit(database, {"data/twitch_collection_status.json": b"{broken"})
    with pytest.raises(StorageError) as broken:
        guard.load_published()
    assert broken.value.code == "INVALID_SOURCE_JSON"


def test_the_command_stops_before_any_decision_when_the_database_is_unavailable(monkeypatch, tmp_path, capsys):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    with pytest.raises(StorageError):
        guard.main()
    assert not output.exists() and capsys.readouterr().out == ""


def test_the_command_writes_the_decision_for_the_workflow(database, monkeypatch, tmp_path, capsys):
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, "data/twitch_collection_status.json": receipt()})
    output, summary = tmp_path / "output", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("TRIGGER_SOURCE", "cloudflare")
    monkeypatch.setenv("TARGET_SLOT", SLOT)
    monkeypatch.setenv("FORCE_COLLECTION", "false")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(guard, "datetime", Clock)
    guard.main()
    assert json.loads(capsys.readouterr().out) == {
        "should_collect": False, "target_slot": SLOT, "trigger_source": "cloudflare", "reason": "already_published"}
    assert output.read_text() == f"should_collect=false\ntarget_slot={SLOT}\ntrigger_source=cloudflare\nreason=already_published\n"
    assert "already_published" in summary.read_text(encoding="utf-8")
