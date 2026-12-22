"""The archive must hold a verified copy of every finished day before pruning."""
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.archive_twitch_history import MANIFEST, Releases, archive, finished_days
from tests import database as fixtures


class MemoryReleases:
    def __init__(self, corrupt=False):
        self.assets, self.created, self.corrupt = {}, [], corrupt

    def ensure(self, tag, month):
        if tag not in self.assets:
            self.assets[tag] = {}
            self.created.append(tag)

    def download(self, tag, name, directory):
        raw = self.assets.get(tag, {}).get(name)
        if raw is None:
            return None
        if self.corrupt and name.endswith(".gz"):
            raw = gzip.compress(b"{}", mtime=0)
        (directory / name).write_bytes(raw)
        return raw

    def upload(self, tag, path):
        self.assets[tag][path.name] = path.read_bytes()


def write_days(root, days):
    history = root / "data/twitch_history"
    history.mkdir(parents=True, exist_ok=True)
    for day in days:
        (history / f"{day}.json").write_text(json.dumps({"schema_version": 1, "date": day, "hours": {}}), encoding="utf-8")
    return history


def test_only_days_before_the_newest_window_are_finished(tmp_path):
    history = write_days(tmp_path, ["2026-10-30", "2026-10-31", "2026-11-13", "2026-11-14", "2026-11-16"])
    assert finished_days(history, 3) == ["2026-10-30", "2026-10-31", "2026-11-13"]
    assert finished_days(history, 1) == ["2026-10-30", "2026-10-31", "2026-11-13", "2026-11-14"]
    with pytest.raises(ValueError):
        finished_days(history, 0)


def test_archive_uploads_verified_copies_per_month_and_skips_unchanged_days(tmp_path):
    history = write_days(tmp_path, ["2026-10-31", "2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"])
    releases = MemoryReleases()
    report = archive(history, releases, keep_days=3)
    assert report["archived"] == ["2026-10-31", "2026-11-01", "2026-11-02"]
    assert report["kept_on_site"] == 3
    assert releases.created == ["twitch-history-2026-10", "twitch-history-2026-11"]
    november = releases.assets["twitch-history-2026-11"]
    assert gzip.decompress(november["2026-11-01.json.gz"]) == (history / "2026-11-01.json").read_bytes()
    manifest = json.loads(november[MANIFEST])
    assert list(manifest["days"]) == ["2026-11-01", "2026-11-02"]
    assert manifest["days"]["2026-11-01"]["asset"] == "2026-11-01.json.gz"
    again = archive(history, releases, keep_days=3)
    assert again["archived"] == [] and again["unchanged"] == ["2026-10-31", "2026-11-01", "2026-11-02"]
    # A corrected day file is uploaded again and the manifest follows it.
    (history / "2026-11-01.json").write_text('{"schema_version": 1, "date": "2026-11-01", "hours": {"x": 1}}')
    assert archive(history, releases, keep_days=3)["archived"] == ["2026-11-01"]
    assert gzip.decompress(releases.assets["twitch-history-2026-11"]["2026-11-01.json.gz"]).endswith(b'{"x": 1}}')


def test_an_upload_that_does_not_verify_stops_before_the_manifest(tmp_path):
    history = write_days(tmp_path, ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"])
    releases = MemoryReleases(corrupt=True)
    with pytest.raises(RuntimeError):
        archive(history, releases, keep_days=3)
    assert MANIFEST not in releases.assets["twitch-history-2026-11"]


def test_a_recreated_day_with_fewer_hours_never_replaces_its_archive(tmp_path):
    history = write_days(tmp_path, ["2026-11-02", "2026-11-03", "2026-11-04"])
    full = {"schema_version": 1, "date": "2026-11-01", "hours": {"a": 1, "b": 2}}
    (history / "2026-11-01.json").write_text(json.dumps(full))
    releases = MemoryReleases()
    archive(history, releases, keep_days=3)
    kept = releases.assets["twitch-history-2026-11"]["2026-11-01.json.gz"]
    (history / "2026-11-01.json").write_text(json.dumps({**full, "hours": {"a": 1}}))
    report = archive(history, releases, keep_days=3)
    assert report["conflicts"] == ["2026-11-01"] and report["archived"] == []
    assert releases.assets["twitch-history-2026-11"]["2026-11-01.json.gz"] == kept


def day_files(root, days):
    history = write_days(root, days)
    return {f"data/twitch_history/{path.name}": path.read_bytes() for path in history.glob("*.json")}


def test_finished_days_are_read_from_wherever_the_views_flag_says_they_live(database, tmp_path):
    from scripts.archive_twitch_history import _archive_database

    moved_days = day_files(tmp_path / "views", ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"])
    frontend_days = day_files(tmp_path / "frontend", ["2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"])
    fixtures.seed(database, fixtures.VIEWS, moved_days)
    # Before the move the day files are documents of the frontend source.
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, **frontend_days})
    releases = MemoryReleases()
    mirrored = _archive_database(releases, 3)
    assert mirrored["source"] == "frontend" and mirrored["archived"] == ["2026-10-01"]
    assert mirrored["generation"] == 1
    # The flag moves them: the same job now reads the database-only views source.
    fixtures.commit(database, {fixtures.views.FLAG: fixtures.VIEWS_FLAG})
    moved = _archive_database(releases, 3)
    assert moved["source"] == "database" and moved["generation"] == 1 and moved["archived"] == ["2026-11-01"]
    assert gzip.decompress(releases.assets["twitch-history-2026-11"]["2026-11-01.json.gz"]) == \
        moved_days["data/twitch_history/2026-11-01.json"]
    # Archiving only reads the database.
    assert fixtures.head(database, fixtures.VIEWS)["generation"] == 1 and fixtures.head(database)["generation"] == 2


def test_the_command_archives_from_the_database_without_a_frontend_checkout(database, tmp_path, monkeypatch, capsys):
    from scripts import archive_twitch_history as command

    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, fixtures.views.FLAG: fixtures.VIEWS_FLAG})
    fixtures.seed(database, fixtures.VIEWS, day_files(tmp_path / "views", [
        "2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"]))
    releases = MemoryReleases()
    monkeypatch.setattr(command, "Releases", lambda repository: releases)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert command.main(["--keep-days", "3", "--repository", "owner/archive"]) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["archived"] == ["2026-11-01"] and report["source"] == "database"
    assert "2026-11-01.json.gz" in releases.assets["twitch-history-2026-11"]
    with pytest.raises(SystemExit):
        command.main(["--frontend", "frontend", "--repository", "owner/archive"])


def test_an_empty_history_archives_nothing(database):
    from scripts.archive_twitch_history import _archive_database

    fixtures.seed(database, fixtures.FRONTEND, fixtures.FRONTEND_SEED)
    report = _archive_database(MemoryReleases(), 3)
    assert report["archived"] == [] and report["source"] == "frontend"


class GhReleases(Releases):
    """The real class on a fake gh: drafts are in the listing only."""
    def __init__(self, listing=()):
        super().__init__("owner/archive")
        self.listing, self.files, self.calls, self.broken = list(listing), {}, [], False

    def _gh(self, *args, text=True):
        self.calls.append(args)
        if self.broken:
            return SimpleNamespace(returncode=1, stdout="" if text else b"")
        if args[:2] == ("release", "create"):
            self.listing.append({"id": 1, "draft": True, "tag_name": args[2], "assets": []})
        if "PATCH" in args:
            for release in self.listing:
                if args[3].endswith(f"/releases/{release['id']}"):
                    release["draft"] = True
        if args[0] == "api" and "/assets/" in args[-1]:
            return SimpleNamespace(returncode=0, stdout=self.files[int(args[-1].rsplit("/", 1)[1])])
        return SimpleNamespace(returncode=0, stdout="".join(json.dumps(release) + "\n" for release in self.listing))


def test_a_new_month_is_a_draft_and_is_created_once():
    releases = GhReleases()
    releases.ensure("twitch-history-2026-12", "2026-12")
    releases.ensure("twitch-history-2026-12", "2026-12")
    created = [call for call in releases.calls if call[:2] == ("release", "create")]
    assert len(created) == 1 and "--draft" in created[0]


def test_a_failed_request_is_never_read_as_a_missing_month_or_file(tmp_path):
    releases = GhReleases([{"id": 1, "draft": True, "tag_name": "twitch-history-2026-12", "assets": [{"id": 7, "name": MANIFEST}]}])
    releases.files[7] = b"{}"
    assert releases.download("twitch-history-2026-12", MANIFEST, tmp_path) == b"{}"
    assert (tmp_path / MANIFEST).read_bytes() == b"{}"
    assert releases.download("twitch-history-2026-12", "2026-12-01.json.gz", tmp_path) is None
    releases.broken = True
    with pytest.raises(RuntimeError):
        releases.ensure("twitch-history-2026-12", "2026-12")
    with pytest.raises(RuntimeError):
        releases.download("twitch-history-2026-12", MANIFEST, tmp_path)
    assert not any(call[:2] == ("release", "create") for call in releases.calls)


def test_a_published_month_becomes_a_draft_once():
    releases = GhReleases([{"id": 1, "draft": False, "tag_name": "twitch-history-2026-12", "assets": []}])
    releases.ensure("twitch-history-2026-12", "2026-12")
    releases.ensure("twitch-history-2026-12", "2026-12")
    assert releases.listing[0]["draft"] is True
    assert sum("PATCH" in call for call in releases.calls) == 1


def test_two_releases_for_one_month_stop_the_archive():
    month = {"id": 1, "draft": True, "tag_name": "twitch-history-2026-12", "assets": []}
    with pytest.raises(RuntimeError):
        GhReleases([month, month]).ensure("twitch-history-2026-12", "2026-12")


def test_both_archive_jobs_can_see_drafts():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/archive-twitch-history.yml"
    jobs = path.read_text(encoding="utf-8").split("\njobs:\n")[1].split("\n  prune:\n")
    assert len(jobs) == 2 and all("permissions:\n      contents: write\n" in job for job in jobs)
