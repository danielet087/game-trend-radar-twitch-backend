"""The database-only Twitch views source."""
import json

import pytest

from radar_core.storage import primary_store
from radar_core.storage.sql import StorageError
from radar_backend.publication.twitch import merge_frozen_snapshot, publish_snapshot
from radar_backend.state import twitch_views_store as views
from tests import database as fixtures
from tests.test_twitch_publication import durable_payload, later_payload

VIEWS = views.REPOSITORY + "@" + views.BRANCH
SEED = {
    "data/twitch_history/2026-09-28.json": b'{"schema_version": 1, "date": "2026-09-28", "hours": []}',
    "data/twitch_series/index.json": b'{"schema_version": 1}',
}


@pytest.fixture
def database(database):
    """The shared database with a small views source."""
    fixtures.seed(database, VIEWS, SEED)
    return database


def stored(client):
    return primary_store.read_files(client, VIEWS)[1]


def test_a_write_never_overwrites_a_newer_generation(database, tmp_path):
    root = tmp_path / "checkout"
    assert views.materialize(root)["generation"] == 1
    (root / "data/twitch_series/index.json").write_bytes(b'{"schema_version": 1, "mine": true}')
    head = primary_store.read_files(database, VIEWS, paths=())[0]
    primary_store.publish_patch(database, VIEWS, base_generation=head["generation"],
                                changed={"data/twitch_history_close/2026-09-27.json": b'{"other": 1}'},
                                operation_id="other-writer", projection_required=False)
    with pytest.raises(StorageError) as stale:
        views.sync(root, payload_revision="e" * 64, base_generation=1)
    assert stale.value.code == "STALE_GENERATION"
    assert stored(database)["data/twitch_series/index.json"] == SEED["data/twitch_series/index.json"]
    assert views.sync(root, payload_revision="e" * 64, base_generation=2)["status"] == "written"


def test_read_into_and_delete_work_on_the_views_source_only(database, tmp_path):
    head = views.read_into(tmp_path, ("data/twitch_history/",))
    assert sorted(views.local_views(tmp_path)) == ["data/twitch_history/2026-09-28.json"]
    assert views.read(())[1] == {} and head["generation"] == 1
    with pytest.raises(ValueError):
        views.delete(["data/twitch_live.json"], base_generation=1, payload_revision="f" * 64)
    with pytest.raises(StorageError):
        views.delete(["data/twitch_history/2026-09-28.json"], base_generation=7, payload_revision="f" * 64)
    result = views.delete(["data/twitch_history/2026-09-28.json"], base_generation=1, payload_revision="f" * 64)
    assert result == {"status": "written", "generation": 2, "deleted": 1}
    assert sorted(stored(database)) == ["data/twitch_series/index.json"]


def test_materialize_refuses_a_source_without_the_series_index(database, tmp_path):
    views.delete(["data/twitch_series/index.json"], base_generation=1, payload_revision="f" * 64)
    with pytest.raises(StorageError) as missing:
        views.materialize(tmp_path)
    assert missing.value.code == "MISSING_VIEWS"


def test_sync_writes_differences_and_deletions_then_is_idempotent(database, tmp_path):
    root = tmp_path / "checkout"
    (root / "data/twitch_history_close").mkdir(parents=True)
    (root / "data/twitch_history_close/2026-09-28.json").write_bytes(b'{"games": {}}')
    # A file under a former view directory is not a view (the compact view left on 2026-12-04).
    (root / "data/twitch_history_compact").mkdir(parents=True)
    (root / "data/twitch_history_compact/2026-09-28.json").write_bytes(b'{"games": {}}')
    (root / "data/twitch_series").mkdir(parents=True)
    (root / "data/twitch_series/index.json").write_bytes(SEED["data/twitch_series/index.json"])
    (root / "data/twitch_live.json").write_bytes(b'{"not": "a view"}')
    first = views.sync(root, payload_revision="a" * 64, base_generation=1)
    assert first["status"] == "written" and first["changed"] == 1 and first["deleted"] == 1
    assert stored(database) == {"data/twitch_history_close/2026-09-28.json": b'{"games": {}}',
                                "data/twitch_series/index.json": SEED["data/twitch_series/index.json"]}
    assert views.sync(root, payload_revision="a" * 64, base_generation=2)["status"] == "unchanged"


def test_materialize_replaces_local_views_and_leaves_other_files(database, tmp_path):
    root = tmp_path / "checkout"
    (root / "data/twitch_history_close").mkdir(parents=True)
    (root / "data/twitch_history_close/stale.json").write_bytes(b"{}")
    (root / "data/catalog.json").write_bytes(b'{"keep": 1}')
    assert views.materialize(root) == {"generation": 1, "files": 2}
    assert views.local_views(root) == SEED
    assert (root / "data/catalog.json").read_bytes() == b'{"keep": 1}'
    assert views.remove_local(root) == 2
    assert views.local_views(root) == {} and not (root / "data/twitch_history").exists()


def test_an_unreachable_database_stops_the_merge_before_anything_changes(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data/twitch_live.json").write_bytes(b'{"kept": true}')
    with pytest.raises(StorageError) as unreachable:
        merge_frozen_snapshot(durable_payload(), tmp_path, source_revision="c" * 64, payload_revision="d" * 64)
    assert unreachable.value.code == "INVALID_CONFIG"
    assert [path.name for path in tmp_path.rglob("*.json")] == ["twitch_live.json"]
    assert (tmp_path / "data/twitch_live.json").read_bytes() == b'{"kept": true}'


def test_a_publication_keeps_the_views_source_and_drops_views_from_the_frontend(database, tmp_path):
    # A stale writer put a view back into the frontend source.
    stale = "data/twitch_history/2026-09-28.json"
    fixtures.seed(database, fixtures.FRONTEND, {**fixtures.FRONTEND_SEED, stale: b'{"stale": true}'})
    fixtures.commit(database, {"data/twitch_series/index.json": fixtures.EMPTY_INDEX}, [stale], source=VIEWS)
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    # An old closing view that exists only in the views source survives the next hour.
    old_close = "data/twitch_history_close/2026-09-01.json"
    assert old_close not in stored(database)
    fixtures.commit(database, {old_close: b'{"kept": true}'}, source=VIEWS)
    receipt = publish_snapshot(later_payload(), fixtures.workspace(tmp_path))
    held = fixtures.head(database)["manifest"]
    assert not any(views.is_view(path) for path in held)
    assert "data/twitch_live.json" in held and "data/twitch_collection_status.json" in held
    assert receipt.changed is True and receipt.published_revision == fixtures.head(database)["manifest_digest"]
    after = stored(database)
    assert stale not in after and after[old_close] == b'{"kept": true}'
    assert set(json.loads(after["data/twitch_history/2026-09-29.json"])["hours"]) == {
        "2026-09-28T16:00:00Z", "2026-09-28T18:00:00Z"}
    assert fixtures.stored_json(database, "data/twitch_collection_status.json")["target_slot"] == "2026-09-28T18:00:00Z"
