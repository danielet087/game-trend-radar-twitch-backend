"""Every test is offline: the database is SQLite and Turso is unreachable."""
import pytest

from radar_core.storage import primary
from tests import database as fixtures


@pytest.fixture(autouse=True)
def no_production_database(monkeypatch):
    """No test reaches Turso, even on a runner whose environment holds its credentials."""
    for name in ("TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def database(monkeypatch):
    """An empty database behind ``primary.client()``; a test seeds the sources it needs."""
    client = fixtures.new_database()
    monkeypatch.setattr(primary, "client", lambda: client)
    yield client
    client.close()


@pytest.fixture
def production(database):
    """The database as production holds it: frontend documents and the moved Twitch views."""
    fixtures.seed_production(database)
    return database


@pytest.fixture
def mirror(database):
    """The stage before the views moved: they are documents of the frontend source."""
    fixtures.seed_mirror(database)
    return database


@pytest.fixture
def follower_cache(database):
    """This repository's own source, where the follower cache document lives."""
    fixtures.seed(database, fixtures.TWITCH, fixtures.TWITCH_SEED)
    return database


@pytest.fixture
def followers(follower_cache, monkeypatch, request):
    """The follower cache for collection tests.

    The cache keeps rows observed in the last 24 hours, so its clock is set to
    the fixed ``NOW`` the test module observes at, where it defines one.
    """
    now = getattr(request.module, "NOW", None)
    if now is not None:
        fixtures.freeze_follower_clock(monkeypatch, now)
    return follower_cache
