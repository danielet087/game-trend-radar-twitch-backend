"""The one-time move: both copies must match before the views leave the frontend source."""
from datetime import datetime, timezone
import json

import pytest

from radar_core.publication import publish_with_retry
from radar_backend.publication.twitch import publish_snapshot
from radar_backend.state import twitch_views_store as views
from scripts import move_twitch_views as move
from tests import database as fixtures
from tests.test_twitch_publication import compare_publishers, durable_payload, later_payload

VIEWS = fixtures.VIEWS
INDEX = "data/twitch_series/index.json"
SEED = {
    "data/twitch_history/2026-09-28.json": b'{"schema_version": 1, "date": "2026-09-28", "hours": []}',
    INDEX: b'{"schema_version": 1}',
}
PATHS = (*views.PREFIXES, views.FLAG)
MOVED_AT = datetime(2026, 11, 18, 3, 0, tzinfo=timezone.utc)


@pytest.fixture
def database(database):
    """The stage before the move, with a small views source to mirror into."""
    fixtures.seed(database, fixtures.FRONTEND, fixtures.FRONTEND_SEED)
    fixtures.seed(database, VIEWS, SEED)
    return database


def frontend_views(database):
    return {path: raw for path, raw in fixtures.stored(database).items() if views.is_view(path)}


def run_move(repository, reports, revision="1" * 64):
    return publish_with_retry(
        repository, lambda root: move.cutover(root, payload_revision=revision, reports=reports, now=MOVED_AT),
        paths=PATHS, message="data: move the Twitch views", input_revision="move", payload_revision=revision)


def run_restore(repository, reports, revision="2" * 64):
    return publish_with_retry(
        repository, lambda root: move.restore(root, reports=reports),
        paths=PATHS, message="data: return the Twitch views", input_revision="restore", payload_revision=revision)


def test_the_move_copies_missed_changes_then_takes_the_views_out_of_the_frontend_source(database, tmp_path, capsys):
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    moving = frontend_views(database)
    assert moving and "TWITCH_VIEWS mirror status=written" in capsys.readouterr().out
    # A mirror write that was missed: the frontend copy is still authoritative.
    fixtures.commit(database, {INDEX: b'{"schema_version": 1, "stale": true}'}, source=VIEWS)

    reports = []
    receipt = run_move(fixtures.workspace(tmp_path), reports)
    assert receipt.changed is True and receipt.published_revision == fixtures.head(database)["manifest_digest"]
    report = reports[-1]
    assert report["status"] == "moved" and report["differences_before"]["different"] == 1
    assert report["copied"]["status"] == "written" and report["removed_from_frontend"] == len(moving)
    assert frontend_views(database) == {}
    assert fixtures.last_change(database) == {*moving, views.FLAG}
    flag = fixtures.stored_json(database, views.FLAG)
    assert flag["home"] == "database" and flag["source"] == views.SOURCE and flag["files"] == len(moving)
    assert flag["moved_at"] == "2026-11-18T03:00:00Z"
    assert fixtures.stored(database, VIEWS) == moving and views.mode_in_database() == "primary"

    # The next collection follows the flag: the views stay in the views source only.
    publish_snapshot(later_payload(), fixtures.workspace(tmp_path))
    assert "TWITCH_VIEWS primary status=written" in capsys.readouterr().out
    assert frontend_views(database) == {}
    held = fixtures.stored(database, VIEWS)

    # A stale writer that puts views back cannot remove the flag; moving again drops them.
    fixtures.commit(database, {INDEX: b'{"schema_version": 1, "tiny": true}\n'})
    again = []
    run_move(fixtures.workspace(tmp_path), again, revision="6" * 64)
    assert again[-1] == {"status": "already_moved", "removed_stale_views": 1}
    assert frontend_views(database) == {} and views.FLAG in fixtures.head(database)["manifest"]
    assert fixtures.stored(database, VIEWS) == held

    # Restore undoes the move: the views source returns to the frontend source and the flag goes.
    back = []
    run_restore(fixtures.workspace(tmp_path), back)
    assert back[-1]["status"] == "restored" and back[-1]["files"] == len(held)
    assert views.FLAG not in fixtures.head(database)["manifest"] and views.mode_in_database() == "mirror"
    assert frontend_views(database) == held
    publish_snapshot(later_payload(), fixtures.workspace(tmp_path))
    assert "TWITCH_VIEWS mirror status=unchanged" in capsys.readouterr().out
    twice = []
    run_restore(fixtures.workspace(tmp_path), twice, revision="7" * 64)
    assert twice[-1] == {"status": "not_moved", "frontend_files": len(held)}


def test_the_move_refuses_a_frontend_without_views(database, tmp_path):
    with pytest.raises(ValueError):
        move.cutover(tmp_path, payload_revision="1" * 64, reports=[])
    before = fixtures.head(database)["generation"]
    with pytest.raises(ValueError, match="no Twitch series index"):
        run_move(fixtures.workspace(tmp_path), [])
    assert fixtures.head(database)["generation"] == before


def test_the_dry_run_compares_both_database_copies(database):
    fixtures.commit(database, {**SEED, "data/twitch_history_close/2026-09-27.json": b'{"only": "frontend"}',
                               INDEX: b'{"schema_version": 1, "newer": true}'})
    before = {source: fixtures.head(database, source)["generation"] for source in (fixtures.FRONTEND, VIEWS)}
    report = move.compare_in_database()
    assert report["mode"] == "mirror" and report["frontend_files"] == 3 and report["views_files"] == 2
    assert (report["only_frontend"], report["only_database"], report["different"]) == (1, 0, 1)
    assert report["examples"]["different"] == [INDEX]
    assert before == {source: fixtures.head(database, source)["generation"] for source in (fixtures.FRONTEND, VIEWS)}


def test_the_command_moves_and_restores_without_a_clone_or_a_token(database, tmp_path, monkeypatch, capsys):
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    moving = frontend_views(database)
    for name in ("FRONTEND_REPO_TOKEN", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    capsys.readouterr()

    assert move.main([]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["status"] == "compared" and dry["mode"] == "mirror" and dry["frontend_files"] == len(moving)
    assert frontend_views(database) == moving

    assert move.main(["--apply"]) == 0
    moved = json.loads(capsys.readouterr().out)
    assert moved["status"] == "moved" and moved["copied"] == {"status": "identical"}
    assert moved["changed"] is True and moved["attempts"] == 1
    assert moved["published_revision"] == fixtures.head(database)["manifest_digest"]
    assert frontend_views(database) == {} and views.mode_in_database() == "primary"

    monkeypatch.setenv("GITHUB_RUN_ID", "2")
    assert move.main(["--restore"]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["status"] == "restored" and restored["changed"] is True
    assert frontend_views(database) == moving and views.mode_in_database() == "mirror"


def test_the_move_writes_what_it_wrote_through_the_git_bridge(tmp_path, monkeypatch):
    """Publication, move, the next hour and the restore leave the same commits either way."""
    def seed(client):
        fixtures.seed(client, fixtures.FRONTEND, fixtures.FRONTEND_SEED)
        fixtures.seed(client, VIEWS, SEED)

    reports = {"moved": [], "restored": []}
    old, new, generation = compare_publishers(tmp_path, monkeypatch, seed, [
        lambda repository: publish_snapshot(durable_payload(), repository()),
        lambda repository: run_move(repository(), reports["moved"]),
        lambda repository: publish_snapshot(later_payload(), repository()),
        lambda repository: run_restore(repository(), reports["restored"]),
    ])
    assert old == new and all(receipt["changed"] for receipt in new)
    assert generation == 5
    # Each publisher ran every step once and reported the same.
    assert reports["moved"][0] == reports["moved"][1] and reports["moved"][0]["status"] == "moved"
    assert reports["restored"][0] == reports["restored"][1] and reports["restored"][0]["status"] == "restored"
