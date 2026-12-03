"""Exercise the production input command with legacy collectors unavailable.

A fresh process reads the four inputs from one SQLite snapshot of the frontend
source, the way the workflow reads them from Turso, with the network and the
old ``collectors`` namespace blocked.
"""

import json
from pathlib import Path
import shlex
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]

CASES = [
    ("complete", None, None),
    ("with-store-facts", "store_facts", "present"),
    ("missing-tracking", "tracking", "missing"),
    ("missing-catalog", "catalog", "missing"),
    ("missing-mapping", "mapping", "missing"),
    ("missing-discovery", "discovery", "missing"),
    ("invalid-tracking", "tracking", "invalid"),
    ("invalid-catalog", "catalog", "invalid"),
    ("invalid-mapping", "mapping", "invalid"),
    ("invalid-discovery", "discovery", "invalid"),
    ("corrupt-tracking", "tracking", "json"),
    ("corrupt-catalog", "catalog", "json"),
    ("corrupt-mapping", "mapping", "json"),
    ("corrupt-discovery", "discovery", "json"),
    ("database-unavailable", None, "unavailable"),
    ("source-not-activated", None, "inactive"),
]

RUN_INPUTS = r"""
from datetime import datetime, timezone
import importlib.abc
import json
from pathlib import Path
import socket
import sys

class BlockCollectors(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "collectors" or fullname.startswith("collectors."):
            raise AssertionError("legacy dependency: " + fullname)

sys.meta_path.insert(0, BlockCollectors())

def no_network(*args, **kwargs):
    raise AssertionError("the workflow input test attempted live network access")

socket.create_connection = no_network
from radar_core.storage import data_home, documents as storage, primary, primary_store
from radar_core.storage.sql import SqliteClient, StorageError
from scripts import load_twitch_tracking as loader
from radar_backend.adapters import database_inputs
from radar_backend.adapters import steam_twitch_mapping as mapping
from radar_backend.domain.steam_twitch_mapping import STORE_FACTS_PATH
import requests
requests.sessions.Session.request = no_network

case = json.loads(sys.argv[1])
directory = Path(sys.argv[2])
stamp = "2026-10-01T12:00:00Z"
now = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
events = []
paths = {
    "tracking": database_inputs.TRACKING,
    "catalog": database_inputs.CATALOG,
    "mapping": database_inputs.MAPPING,
    "discovery": database_inputs.DISCOVERY,
}
documents = {
    "tracking": {"schema_version": 1, "updated_at": stamp, "games": {}},
    "catalog": {
        "version": 2,
        "generated_at": stamp,
        "count": 1,
        "games": [{
            "appid": 100,
            "name": "Steam game",
            "followers": 5000,
            "release_precision": "day",
            "release_start": "2026-10-01",
            "release_end": "2026-10-01",
            "tags": ["Action"],
        }],
    },
    "mapping": {"schema_version": 1, "updated_at": stamp, "games": {}},
    "discovery": {"schema_version": 1, "updated_at": stamp, "games": {}},
}
fault, target = case.get("fault"), case.get("path")
stored = {paths[name]: json.dumps(document).encode() for name, document in documents.items()}
if fault == "invalid":
    invalid = {
        "tracking": None,
        "catalog": {**documents["catalog"], "count": 2},
        "mapping": {**documents["mapping"], "games": []},
        "discovery": None,
    }
    stored[paths[target]] = json.dumps(invalid[target]).encode()
elif fault == "json":
    stored[paths[target]] = b"{"
elif fault == "missing":
    del stored[paths[target]]
elif fault == "present":
    # Store facts are optional and only add Early Access records to the catalog.
    stored[STORE_FACTS_PATH] = json.dumps({"schema_version": 1, "games": {}}).encode()
stored[data_home.FLAG] = data_home.document(site="database", git_projection=False)

client = SqliteClient(directory / "radar.sqlite")
storage.initialize(client)
if fault != "inactive":
    primary_store.bootstrap_primary(client, database_inputs.SOURCE, stored, "a" * 40)

def connect():
    events.append(("connect",))
    if fault == "unavailable":
        raise StorageError("AUTHORIZATION_FAILED", "fixture")
    return client

class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        events.append(("clock",))
        assert tz is timezone.utc
        return now

def observe_validation(name, validator):
    def validate(payload):
        events.append(("validate", name))
        return validator(payload)
    return validate

normalize = mapping.normalize_steam_catalog

def observe_catalog(payload, clock):
    events.append(("normalize", clock.isoformat()))
    rows = normalize(payload, clock)
    assert rows[0]["steam_appid"] == "100"
    assert rows[0]["is_recent"] is True
    assert rows[0]["release_at"] == "2026-09-30T16:00:00Z"
    return rows

primary.client = connect
database_inputs.datetime = FrozenDateTime
mapping.normalize_steam_catalog = observe_catalog
for name in ("tracking", "mapping", "discovery"):
    attribute = "validate_persisted_" + name
    setattr(database_inputs, attribute, observe_validation(name, getattr(database_inputs, attribute)))

# One connection and one read give every document; then the original checks, in order.
full_order = [
    ("connect",),
    ("validate", "tracking"),
    ("clock",),
    ("normalize", now.isoformat()),
    ("validate", "mapping"),
    ("validate", "discovery"),
]
head = None if fault in {"inactive", "unavailable"} else primary_store.read_files(client, database_inputs.SOURCE, paths=())[0]
proof = head and {"provider": "turso", "source_id": database_inputs.SOURCE, "revision": head["revision"],
                  "manifest_digest": head["manifest_digest"], "generation": head["generation"]}
if fault in {"missing", "invalid", "json", "unavailable", "inactive"}:
    try:
        loader.load_published_inputs()
    except Exception as error:
        if fault == "invalid":
            assert type(error) is ValueError, (type(error), str(error))
            last = ("normalize", now.isoformat()) if target == "catalog" else ("validate", target)
        else:
            assert type(error) is StorageError, (type(error), str(error))
            assert error.code == {"missing": "INVALID_TWITCH_DATABASE_INPUT", "json": "INVALID_TWITCH_DATABASE_INPUT",
                                  "unavailable": "AUTHORIZATION_FAILED", "inactive": "PRIMARY_NOT_ACTIVE"}[fault]
            last = ("connect",)
        assert events == full_order[:full_order.index(last) + 1], events
    else:
        raise AssertionError("invalid or missing input was accepted")
elif case.get("cli"):
    sys.argv = ["loader", *case["cli"]]
    loader.main()
    output = directory / "output"
    assert json.loads((output / "twitch_tracking_input.json").read_text()) == documents["tracking"]
    assert json.loads((output / "steam_catalog_input.json").read_text()) == {**documents["catalog"], "_source_snapshot": proof}
    assert json.loads((output / "twitch_steam_mapping_input.json").read_text()) == documents["mapping"]
    assert json.loads((output / "twitch_steam_discovery_input.json").read_text()) == documents["discovery"]
    assert events == full_order, events
else:
    result = loader.load_published_inputs()
    assert result["source_snapshot"] == proof and "source_commit" not in result
    assert result["tracking_state"] == documents["tracking"]
    assert result["steam_catalog"] == {**documents["catalog"], "_source_snapshot": proof}
    assert result["steam_mapping_state"] == documents["mapping"]
    assert result["steam_discovery_state"] == documents["discovery"]
    assert events == full_order, events
# Loading never writes: the source is at the generation it was seeded with.
if head:
    assert primary_store.read_files(client, database_inputs.SOURCE, paths=())[0] == head
assert not any(name == "collectors" or name.startswith("collectors.") for name in sys.modules)
"""


def run_inputs(case, tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", RUN_INPUTS, json.dumps(case), str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("name,path,fault", CASES, ids=[case[0] for case in CASES])
def test_workflow_bundle_reads_one_snapshot_without_legacy_collectors(tmp_path, name, path, fault):
    run_inputs({"path": path, "fault": fault}, tmp_path)


def test_production_workflow_input_arguments_write_the_validated_bundle(tmp_path):
    workflow = (ROOT / ".github/workflows/collect.yml").read_text()
    command = next(
        line.strip().removeprefix("run: ")
        for line in workflow.splitlines()
        if "run: python -m scripts.load_twitch_tracking " in line
    )
    arguments = shlex.split(command)[3:]
    arguments = [
        str(tmp_path / argument) if argument.startswith("output/") else argument
        for argument in arguments
    ]
    stdout = run_inputs({"cli": arguments}, tmp_path)
    assert stdout.startswith("Loaded database snapshot {'provider': 'turso', "
                             "'source_id': 'danielet087/game-trend-radar@main', 'revision': ")
    assert stdout.endswith(": 0 tracking entries, 1 Steam games and 0 mappings and 0 Steam intake discoveries\n")
