"""A day may leave the site only with a closing view and a verified archive."""
import gzip
import json

import pytest

from radar_backend.state.twitch_history_views import CLOSE_PATH, HISTORY_PATH, project_history_views
from scripts.archive_twitch_history import archive
from scripts.prune_twitch_history import Verifier, plan, prune
from tests import database as fixtures
from tests.test_archive_twitch_history import MemoryReleases


def write_day(root, day, viewers=10000):
    path = root / HISTORY_PATH / f"{day}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    hour = f"{day}T01:00:00Z"
    path.write_text(json.dumps({"schema_version": 1, "date": day, "timezone": "Asia/Taipei", "hours": {
        hour: {"generated_at": f"{day}T01:10:00Z", "games": [{"game_id": "1", "viewer_count": viewers}]}}}))


def site(tmp_path, days):
    for day in days:
        write_day(tmp_path, day)
    project_history_views(tmp_path)
    return tmp_path


def test_only_verified_finished_days_with_closing_views_leave(tmp_path):
    days = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-07", "2026-11-08"]
    root = site(tmp_path, days)
    releases = MemoryReleases()
    archive(root / HISTORY_PATH, releases, keep_days=3)
    # 11-02 changed after archiving, 11-03 lost its closing view, 11-04 has a broken archive copy.
    write_day(root, "2026-11-02", viewers=12345)
    (root / CLOSE_PATH / "2026-11-03.json").unlink()
    releases.assets["twitch-history-2026-11"]["2026-11-04.json.gz"] = gzip.compress(b"{}", mtime=0)
    # 11-05 was never archived.
    manifest = json.loads(releases.assets["twitch-history-2026-11"]["twitch-history-manifest.json"])
    del manifest["days"]["2026-11-05"]
    releases.assets["twitch-history-2026-11"]["twitch-history-manifest.json"] = json.dumps(manifest).encode()

    report = plan(root, Verifier(releases, tmp_path / "work-plan"), keep_days=3)
    assert report["remove"] == ["2026-11-01"]
    assert report["kept"] == {"2026-11-02": "site file differs from the archive",
                              "2026-11-03": "no usable closing view",
                              "2026-11-04": "archived copy did not verify",
                              "2026-11-05": "not archived"}
    assert all((root / HISTORY_PATH / f"{day}.json").exists() for day in days)

    removed = prune(root, Verifier(releases, tmp_path / "work-prune"), keep_days=3)
    assert removed["remove"] == ["2026-11-01"]
    remaining = sorted(path.stem for path in (root / HISTORY_PATH).glob("*.json"))
    assert remaining == days[1:]
    # The newest three days always stay, and the closing view outlives the raw file.
    assert (root / CLOSE_PATH / "2026-11-01.json").exists()


def test_a_missing_release_keeps_every_day(tmp_path):
    root = site(tmp_path, ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"])
    report = prune(root, Verifier(MemoryReleases(), tmp_path / "work"), keep_days=3)
    assert report["remove"] == [] and report["kept"] == {"2026-11-01": "not archived"}
    assert (root / HISTORY_PATH / "2026-11-01.json").exists()


DAYS = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]


def archived_site(tmp_path, days=DAYS):
    """Day files with their closing views, archived except the newest three."""
    root = site(tmp_path / "views", days)
    releases = MemoryReleases()
    archive(root / HISTORY_PATH, releases, keep_days=3)
    return root, releases


def test_after_the_move_archived_days_leave_the_database_views_source(database, tmp_path, monkeypatch):
    from radar_core.storage import primary
    from radar_core.storage.sql import StorageError
    from radar_backend.state import twitch_views_store as views
    from scripts.prune_twitch_history import prune_database

    root, releases = archived_site(tmp_path)
    (root / CLOSE_PATH / "2026-11-02.json").unlink()
    fixtures.seed(database, fixtures.VIEWS, views.local_views(root))

    dry = prune_database(Verifier(releases, tmp_path / "a"), 3, apply=False, payload_revision=None, work=tmp_path / "w1")
    assert dry["remove"] == ["2026-11-01"] and dry["kept"] == {"2026-11-02": "no usable closing view"}
    assert dry["source"] == "database" and dry["generation"] == 1

    real, calls = primary.write_files, []

    def stale_once(*args, **kwargs):
        calls.append(kwargs["base_generation"])
        if len(calls) == 1:
            raise StorageError("STALE_GENERATION", "moved")
        return real(*args, **kwargs)

    monkeypatch.setattr(primary, "write_files", stale_once)
    done = prune_database(Verifier(releases, tmp_path / "b"), 3, apply=True, payload_revision="9" * 64, work=tmp_path / "w2")
    assert done["remove"] == ["2026-11-01"] and done["generation"] == 2 and calls == [1, 1]
    left = fixtures.stored(database, fixtures.VIEWS)
    assert f"{HISTORY_PATH}2026-11-01.json" not in left and f"{HISTORY_PATH}2026-11-02.json" in left
    assert f"{CLOSE_PATH}2026-11-01.json" in left  # The closing view outlives the raw file.


@pytest.fixture
def command(monkeypatch, tmp_path):
    """The prune command against in-memory releases, as one workflow run."""
    from scripts import prune_twitch_history

    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    for name in ("GITHUB_STEP_SUMMARY", "FRONTEND_REPO_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def run(releases, *arguments):
        monkeypatch.setattr(prune_twitch_history, "Releases", lambda repository: releases)
        return prune_twitch_history.main(["--keep-days", "3", "--repository", "owner/archive", *arguments])

    return run


def test_the_command_prunes_the_views_source_and_never_touches_the_frontend_source(database, tmp_path, command, capsys):
    from radar_backend.state import twitch_views_store as views

    root, releases = archived_site(tmp_path)
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, views.FLAG: fixtures.VIEWS_FLAG})
    fixtures.seed(database, fixtures.VIEWS, views.local_views(root))
    assert command(releases) == 0
    assert "Would remove 2 archived day file(s)" in capsys.readouterr().out
    assert fixtures.head(database, fixtures.VIEWS)["generation"] == 1
    assert command(releases, "--apply") == 0
    assert "Removed 2 archived day file(s)" in capsys.readouterr().out
    left = fixtures.head(database, fixtures.VIEWS)["manifest"]
    assert sorted(path for path in left if path.startswith(HISTORY_PATH)) == [
        f"{HISTORY_PATH}{day}.json" for day in DAYS[2:]]
    assert all(f"{CLOSE_PATH}{day}.json" in left for day in DAYS)
    assert fixtures.head(database)["generation"] == 1


def test_before_the_move_the_command_prunes_the_frontend_source_in_the_database(database, tmp_path, command, capsys):
    from radar_backend.state import twitch_views_store as views

    root, releases = archived_site(tmp_path)
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **views.local_views(root)})
    assert command(releases) == 0
    assert "Would remove 2 archived day file(s)" in capsys.readouterr().out
    assert fixtures.head(database)["generation"] == 1
    assert command(releases, "--apply") == 0
    output = capsys.readouterr().out
    head = fixtures.head(database)
    assert f"Published to the database at {head['manifest_digest']} (changed=True)." in output
    assert fixtures.last_change(database) == {f"{HISTORY_PATH}2026-11-01.json", f"{HISTORY_PATH}2026-11-02.json"}
    assert sorted(path for path in head["manifest"] if path.startswith(HISTORY_PATH)) == [
        f"{HISTORY_PATH}{day}.json" for day in DAYS[2:]]
    assert all(f"{CLOSE_PATH}{day}.json" in head["manifest"] for day in DAYS)
    assert fixtures.stored(database)[fixtures.CATALOG] == fixtures.FRONTEND_SEED[fixtures.CATALOG]
