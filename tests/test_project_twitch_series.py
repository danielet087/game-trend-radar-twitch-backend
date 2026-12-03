"""The projection job rebuilds the views from the database, without a clone or a token."""
import pytest

from radar_core.storage.sql import StorageError
from radar_backend.jobs import project_twitch_series as job
from radar_backend.publication.twitch import publish_snapshot
from radar_backend.state import twitch_views_store as views
from tests import database as fixtures
from tests.test_twitch_publication import durable_payload, later_payload

HEAT = "data/twitch_series/1/2026-09-heat.json"
CLOSE = "data/twitch_history_close/2026-09-29.json"


@pytest.fixture(autouse=True)
def workflow_run(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "7")
    # Without Twitch credentials the job does not look up missing covers.
    for name in ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET", "FRONTEND_REPO_TOKEN", "GITHUB_RUN_ATTEMPT"):
        monkeypatch.delenv(name, raising=False)


def published(database, tmp_path):
    for batch in (durable_payload(), later_payload()):
        publish_snapshot(batch, fixtures.workspace(tmp_path))
    return database


def test_after_the_move_the_job_rebuilds_the_views_source_and_leaves_the_frontend_source(production, tmp_path, capsys):
    published(production, tmp_path)
    held = fixtures.stored(production, fixtures.VIEWS)
    frontend = fixtures.head(production)
    # Two derived views are gone, as after a change to the projection code.
    views.delete([HEAT, CLOSE], base_generation=fixtures.head(production, fixtures.VIEWS)["generation"],
                 payload_revision="5" * 64)
    capsys.readouterr()
    job.main()
    assert "Twitch history projected in the database views source: status=written" in capsys.readouterr().out
    assert fixtures.stored(production, fixtures.VIEWS) == held
    assert fixtures.last_change(production, fixtures.VIEWS) == {HEAT, CLOSE}
    assert fixtures.head(production) == frontend
    # Nothing is left to rebuild: the next run writes nothing.
    job.main()
    assert "status=unchanged" in capsys.readouterr().out
    assert fixtures.stored(production, fixtures.VIEWS) == held


def test_before_the_move_the_job_publishes_the_views_to_the_frontend_source(mirror, tmp_path, capsys):
    published(mirror, tmp_path)
    held = fixtures.stored(mirror)
    fixtures.commit(mirror, deleted=[HEAT, CLOSE])
    capsys.readouterr()
    job.main()
    head = fixtures.head(mirror)
    assert f"Published Twitch history to the database at {head['manifest_digest']}." in capsys.readouterr().out
    assert fixtures.stored(mirror) == held
    assert fixtures.last_change(mirror) == {HEAT, CLOSE}


def test_the_job_stops_when_the_registry_or_the_database_is_missing(database, tmp_path):
    with pytest.raises(StorageError) as inactive:
        job.main()
    assert inactive.value.code == "PRIMARY_NOT_ACTIVE"
    # Views of a tracked game exist, but the frontend source lost its registry.
    fixtures.seed_production(database)
    published(database, tmp_path)
    fixtures.commit(database, deleted=["data/twitch_tracking.json"])
    before = fixtures.stored(database, fixtures.VIEWS)
    with pytest.raises(ValueError, match="Tracking registry is required"):
        job.main()
    assert fixtures.stored(database, fixtures.VIEWS) == before
