"""The production database for offline tests: SQLite, reached the way the jobs reach Turso.

The ``database`` fixture (tests/conftest.py) puts one of these behind
``primary.client()``. The seeds describe production since 2026-11-25: the
frontend source lives in the database with its Git projection off, and since
2026-11-18 the Twitch views live in their own database-only source.
"""
from __future__ import annotations

from datetime import datetime
import functools
import itertools
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import mock

from radar_core.storage import data_home, documents, primary, primary_store, sql
from radar_core.storage.workspace import DatabaseWorkspace
from radar_backend.state import twitch_followers
from radar_backend.state import twitch_views_store as views

FRONTEND = views.REPOSITORY + "@" + views.FRONTEND_BRANCH
VIEWS = views.SOURCE
TWITCH = twitch_followers.SOURCE
# A document another collector owns: Twitch publications must leave it alone.
CATALOG = "data/catalog.json"
FRONTEND_SEED = {
    CATALOG: b'{"version": 1}\n',
    data_home.FLAG: data_home.document(site="database", git_projection=False),
}
VIEWS_FLAG = views.flag_document(generation=1, files=1, raw_bytes=73, moved_at="2026-11-18T00:00:00Z")
EMPTY_INDEX = b'{"games":{},"months":{},"schema_version":1,"timezone":"Asia/Taipei"}\n'
VIEWS_SEED = {views.INDEX: EMPTY_INDEX}
TWITCH_SEED = {"data/twitch_release_dates.json": b'{"schema_version":1,"records":{}}'}
_writers = itertools.count(1)


def new_database(sources=None):
    # Parallel follower lookups save their checkpoints from worker threads (one
    # at a time, under the resolver's lock), as the HTTP client allows.
    with mock.patch.object(sql.sqlite3, "connect", functools.partial(sqlite3.connect, check_same_thread=False)):
        client = sql.SqliteClient()
    documents.initialize(client)
    for source, files in (sources or {}).items():
        seed(client, source, files)
    return client


def encoded(files):
    """Documents as the bytes a source stores; values that are not bytes are JSON."""
    return {path: raw if isinstance(raw, bytes) else json.dumps(raw).encode()
            for path, raw in files.items()}


def seed(client, source, files):
    primary_store.bootstrap_primary(client, source, encoded(files), "a" * 40)


def seed_production(client, files=None):
    """Both Twitch publication sources as production holds them: the views moved out."""
    seed(client, FRONTEND, {**FRONTEND_SEED, views.FLAG: VIEWS_FLAG, **(files or {})})
    seed(client, VIEWS, VIEWS_SEED)


def seed_mirror(client, files=None):
    """The stage before the move (and after --restore): the views are frontend documents."""
    seed(client, FRONTEND, {**FRONTEND_SEED, **(files or {})})
    seed(client, VIEWS, VIEWS_SEED)


def head(client, source=FRONTEND):
    return primary_store.read_files(client, source, paths=())[0]


def stored(client, source=FRONTEND):
    return primary_store.read_files(client, source)[1]


def stored_json(client, path, source=FRONTEND):
    return json.loads(primary_store.read_files(client, source, [path])[1][path])


def commit(client, changed=None, deleted=(), *, source=FRONTEND):
    """Another writer's commit on the newest snapshot."""
    return primary_store.publish_patch(
        client, source, base_generation=head(client, source)["generation"], changed=encoded(changed or {}),
        deleted=deleted, operation_id=f"another-writer-{next(_writers)}", projection_required=False)


def last_change(client, source=FRONTEND):
    """The paths the newest operation on a source wrote or deleted."""
    row = client.execute("SELECT change_manifest_json, deleted_json FROM radar_operations "
                         "WHERE source_id=? ORDER BY generation DESC, rowid DESC LIMIT 1", (source,))[0]
    return set(json.loads(row["change_manifest_json"])) | set(json.loads(row["deleted_json"]))


def commits(client, source=FRONTEND):
    """Everything publications left in a source, for comparing two writers."""
    current, files = primary_store.read_files(client, source)
    operations = [(row["operation_id"], row["payload_revision"], row["change_manifest_json"],
                   row["deleted_json"], row["delivery_target"], row["generation"])
                  for row in client.execute("SELECT * FROM radar_operations WHERE source_id=? "
                                            "ORDER BY generation, rowid", (source,))]
    return (current["generation"], current["revision"], current["manifest_digest"]), files, operations


def workspace(parent, kind=DatabaseWorkspace):
    """What the publishing jobs use: a fresh folder for the frontend source's newest snapshot."""
    return kind(tempfile.mkdtemp(prefix="workspace-", dir=Path(parent)), FRONTEND, disposable_workspace=True)


def put_followers(rows, schema=1, *, client=None):
    """Store a follower cache document, as an earlier collection left it."""
    commit(client or primary.client(),
           {twitch_followers.DATABASE_PATH: {"schema_version": schema, "followers": rows}}, source=TWITCH)


def followers(client=None):
    """The follower rows the cache document holds; None before the first save."""
    files = primary_store.read_files(client or primary.client(), TWITCH, [twitch_followers.DATABASE_PATH])[1]
    raw = files.get(twitch_followers.DATABASE_PATH)
    return None if raw is None else json.loads(raw)["followers"]


def freeze_follower_clock(monkeypatch, now):
    """The cache keeps rows observed in the last 24 hours; tests observe them at a fixed time."""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now

    monkeypatch.setattr(twitch_followers, "datetime", Frozen)


class BackupHoldsLease:
    """Another job holds the database's one lease, as the daily backup does for about ten minutes.

    The database's own lease wait (180 seconds) runs on a fake clock: every job
    that needs the database waits as in production but without real sleeping,
    and gives up with LEASE_BUSY. ``minutes`` frees the lease once that much
    waiting has passed; ``None`` holds it to the end of the test.
    """

    def __init__(self, client, *, minutes=None):
        self.client, self.waited = client, 0.0
        self.free_after = None if minutes is None else minutes * 60
        client.clock = lambda: self.waited
        client.sleep = self._sleep
        self.lease = primary_store.Lease(client, "daily backup", ttl=3600).acquire()

    def _sleep(self, seconds):
        self.waited += seconds
        if self.lease is not None and self.free_after is not None and self.waited >= self.free_after:
            self.release()

    def release(self):
        if self.lease is not None:
            self.lease.release()
            self.lease = None
