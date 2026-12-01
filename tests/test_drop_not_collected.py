"""The one-off removal of the six unwatched categories changes nothing else."""
from collections import Counter
import gzip
import json

import pytest

from radar_backend.state.twitch_history_views import CLOSE_PATH, HISTORY_PATH
from radar_backend.state.twitch_series import SERIES_PATH
from scripts.archive_twitch_history import MANIFEST, compress, sha256
from scripts.drop_not_collected import drop_releases, drop_site, strip

DAY = "2026-11-30"


def raw_day(games_per_hour):
    """A raw day file in the collector's layout: compact, keys in insertion order."""
    hours = {f"2026-11-30T{hour:02d}:00:00Z": {"generated_at": f"2026-11-30T{hour:02d}:10:00Z", "min_viewers": 7000,
                                               "games": [{"game_id": game, "viewer_count": int(game) % 997} for game in games]}
             for hour, games in enumerate(games_per_hour)}
    value = {"schema_version": 1, "date": DAY, "timezone": "Asia/Taipei", "hours": hours}
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def view(games):
    value = {"schema_version": 1, "date": DAY, "timezone": "Asia/Taipei", "view": "close",
             "hours": {"2026-11-30T15:00:00Z": {"generated_at": "2026-11-30T15:10:00Z", "games": [{"game_id": g} for g in games]}}}
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def test_only_the_six_entries_leave_and_every_other_byte_stays():
    new, removed = strip(raw_day([["1", "32399", "2"], ["29595", "1"]]))
    assert removed == Counter({"32399": 1, "29595": 1})
    assert new == raw_day([["1", "2"], ["1"]])
    closed, gone = strip(view(["509660", "7"]))
    assert closed == view(["7"]) and gone == Counter({"509660": 1})
    assert strip(view(["7"])) == (None, Counter())
    # Days archived before the compact layout are indented.
    pretty = lambda games: (json.dumps(json.loads(raw_day(games)), ensure_ascii=False, indent=2) + "\n").encode()
    assert strip(pretty([["1", "509660"]])) == (pretty([["1"]]), Counter({"509660": 1}))


def test_files_it_cannot_reproduce_or_fully_clean_are_refused():
    wide = json.dumps(json.loads(view(["32399"])), indent=4).encode() + b"\n"
    with pytest.raises(ValueError, match="layout"):
        strip(wide)
    value = json.loads(view(["7"]))
    value["hours"]["2026-11-30T15:00:00Z"]["note"] = "2132205352"
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with pytest.raises(ValueError, match="/note"):
        strip(raw)


def test_the_chinese_discovery_lists_lose_the_six_too():
    value = json.loads(view(["7", "32399"]))
    hour = value["hours"]["2026-11-30T15:00:00Z"]
    hour["chinese_discovery"] = {"shortlisted_game_ids": ["7", "29595"], "awaiting_release_evidence": ["29595"],
                                 "audit": {"games": [{"game_id": "32399", "census_channels": 3}, {"game_id": "7"}], "languages": {"zh": 1}}}
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    new, removed = strip(raw)
    assert removed == Counter({"32399": 1, "other": 3})
    clean = json.loads(new)["hours"]["2026-11-30T15:00:00Z"]
    assert clean["games"] == [{"game_id": "7"}]
    assert clean["chinese_discovery"] == {"shortlisted_game_ids": ["7"], "awaiting_release_evidence": [],
                                          "audit": {"games": [{"game_id": "7"}], "languages": {"zh": 1}}}


def test_the_views_source_is_rewritten_with_a_compare_and_swap(tmp_path, monkeypatch):
    from radar_core.storage import documents, primary, primary_store
    from radar_core.storage.sql import SqliteClient, StorageError
    from radar_backend.state import twitch_views_store as views

    series = (json.dumps({"game_id": "1", "points": []}) + "\n").encode()
    seed = {f"{HISTORY_PATH}{DAY}.json": raw_day([["1", "32399"], ["1"]]), f"{CLOSE_PATH}{DAY}.json": view(["498566", "1"]),
            f"{CLOSE_PATH}2026-11-29.json": view(["1"]), f"{SERIES_PATH}index.json": series,
            f"{SERIES_PATH}32399/2026-10.json": series, f"{SERIES_PATH}1/2026-10.json": series}
    client = SqliteClient(tmp_path / "radar.sqlite")
    documents.initialize(client)
    source = views.REPOSITORY + "@" + views.BRANCH
    primary_store.bootstrap_primary(client, source, seed, "seed")
    monkeypatch.setattr(primary, "client", lambda: client)

    dry = drop_site(apply=False, revision=None)
    assert dry["changed"] == [f"{HISTORY_PATH}{DAY}.json", f"{CLOSE_PATH}{DAY}.json"]
    assert dry["removed"] == {"Counter-Strike (32399)": 1, "Slots (498566)": 1} and dry["refused"] == {}
    assert dry["deleted"] == [f"{SERIES_PATH}32399/2026-10.json"]
    assert primary_store.read_files(client, source)[0]["generation"] == 1

    real, calls = primary.write_files, []

    def stale_once(*args, **kwargs):
        calls.append(kwargs["base_generation"])
        if len(calls) == 1:
            raise StorageError("STALE_GENERATION", "moved")
        return real(*args, **kwargs)

    monkeypatch.setattr(primary, "write_files", stale_once)
    done = drop_site(apply=True, revision="9" * 64)
    assert done["written"] and done["generation"] == 2 and calls == [1, 1]
    files = primary_store.read_files(client, source)[1]
    assert files[f"{HISTORY_PATH}{DAY}.json"] == raw_day([["1"], ["1"]])
    assert files[f"{CLOSE_PATH}{DAY}.json"] == view(["1"])
    assert files[f"{CLOSE_PATH}2026-11-29.json"] == seed[f"{CLOSE_PATH}2026-11-29.json"]
    assert files[f"{SERIES_PATH}index.json"] == series and files[f"{SERIES_PATH}1/2026-10.json"] == series
    assert f"{SERIES_PATH}32399/2026-10.json" not in files
    again = drop_site(apply=True, revision="8" * 64)
    assert again["changed"] == [] and again["deleted"] == [] and "written" not in again
    client.close()


class MemoryAssets:
    def __init__(self, releases):
        self.releases, self.next_id, self.calls = {}, 1, []
        for tag, assets in releases.items():
            self.releases[tag] = {}
            for name, raw in assets.items():
                self._add(tag, name, raw)

    def _add(self, tag, name, raw):
        self.releases[tag][name] = (self.next_id, raw)
        self.next_id += 1

    def tags(self):
        return sorted(self.releases)

    def ids(self, tag):
        return {name: number for name, (number, _) in self.releases[tag].items()}

    def download(self, tag, name, directory):
        directory.mkdir(parents=True, exist_ok=True)
        raw = self.releases[tag][name][1]
        (directory / name).write_bytes(raw)
        return raw

    def upload(self, tag, path):
        assert path.name not in self.releases[tag], "an upload never overwrites"
        self.calls.append(("upload", path.name))
        self._add(tag, path.name, path.read_bytes())

    def _find(self, asset_id):
        return next((tag, name) for tag, assets in self.releases.items() for name, (number, _) in assets.items() if number == asset_id)

    def delete(self, asset_id):
        tag, name = self._find(asset_id)
        self.calls.append(("delete", name))
        del self.releases[tag][name]

    def rename(self, asset_id, new):
        tag, name = self._find(asset_id)
        self.calls.append(("rename", name, new))
        self.releases[tag][new] = self.releases[tag].pop(name)


def archived(days):
    tag = "twitch-history-2026-11"
    assets, manifest = {}, {"schema_version": 1, "release": tag, "days": {}}
    for day, raw in days.items():
        packed = compress(raw)
        assets[f"{day}.json.gz"] = packed
        manifest["days"][day] = {"json_sha256": sha256(raw), "json_bytes": len(raw), "gzip_sha256": sha256(packed),
                                 "gzip_bytes": len(packed), "asset": f"{day}.json.gz"}
    assets[MANIFEST] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    return MemoryAssets({tag: assets})


def test_archived_days_are_swapped_only_after_the_new_copy_verifies(tmp_path):
    dirty, clean = raw_day([["1", "499973"]]), raw_day([["1"]])
    assets = archived({"2026-11-01": dirty, "2026-11-02": clean})
    before = dict(assets.releases["twitch-history-2026-11"])

    dry = drop_releases(assets, apply=False, work=tmp_path / "dry")
    assert dry["months"]["twitch-history-2026-11"]["changed"] == ["2026-11-01"]
    assert dry["removed"] == {"Always On (499973)": 1} and assets.calls == []
    assert assets.releases["twitch-history-2026-11"] == before

    done = drop_releases(assets, apply=True, work=tmp_path / "apply")
    assert done["written"]
    held = {name: raw for name, (_, raw) in assets.releases["twitch-history-2026-11"].items()}
    assert sorted(held) == ["2026-11-01.json.gz", "2026-11-02.json.gz", MANIFEST]
    assert gzip.decompress(held["2026-11-01.json.gz"]) == clean
    assert held["2026-11-02.json.gz"] == before["2026-11-02.json.gz"][1]
    manifest = json.loads(held[MANIFEST])
    assert manifest["days"]["2026-11-01"]["json_sha256"] == sha256(clean)
    assert manifest["days"]["2026-11-01"]["gzip_sha256"] == sha256(held["2026-11-01.json.gz"])
    assert manifest["days"]["2026-11-02"] == json.loads(before[MANIFEST][1])["days"]["2026-11-02"]
    assert assets.calls[:3] == [("upload", "2026-11-01.next.json.gz"), ("delete", "2026-11-01.json.gz"),
                                ("rename", "2026-11-01.next.json.gz", "2026-11-01.json.gz")]
    assert drop_releases(assets, apply=True, work=tmp_path / "again")["months"]["twitch-history-2026-11"]["changed"] == []


def test_a_copy_that_does_not_match_its_manifest_stops_every_write(tmp_path):
    assets = archived({"2026-11-01": raw_day([["1", "32399"]]), "2026-11-02": raw_day([["2", "509660"]])})
    number, _ = assets.releases["twitch-history-2026-11"]["2026-11-02.json.gz"]
    assets.releases["twitch-history-2026-11"]["2026-11-02.json.gz"] = (number, compress(raw_day([["2"]])))
    report = drop_releases(assets, apply=True, work=tmp_path)
    assert report["refused"] == {"2026-11-02": "the archived copy does not match its manifest"}
    assert "written" not in report and assets.calls == []
