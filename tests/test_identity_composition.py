"""Exercise the migrated identity graph through collection and local storage."""

from copy import deepcopy
import json

import pytest
import requests

from tests.test_twitch_collection_composition import (
    FakeClient,
    FrozenDateTime,
    NOW,
    STAMP,
    badge,
    dump,
)


class IdentityClient(FakeClient):
    timeout_seconds = 20

    def __init__(self, *, unavailable):
        super().__init__()
        self.request_interval = 0.3
        self.unavailable = unavailable

    def _wait(self):
        pass

    def post(self, url, **options):
        endpoint = url.rsplit("/", 1)[1]
        self.calls.append((endpoint, options["data"], {}))
        if self.unavailable:
            raise requests.ConnectionError("official identity service unavailable")
        if endpoint == "external_game_sources":
            payload = [{"id": 45, "name": "Steam"}]
        else:
            assert endpoint == "external_games"
            payload = [{"id": 88, "uid": "100", "game": 77, "external_game_source": 45}]

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return Response()

    def get(self, endpoint, *, params, **options):
        if endpoint == "games":
            self.calls.append((endpoint, deepcopy(params), options))
            return {
                "data": [
                    {"id": "1", "name": "Different Twitch title", "igdb_id": "77"}
                ],
                "pagination": {},
            }
        return super().get(endpoint, params=params, **options)


@pytest.mark.parametrize("unavailable", [False, True])
def test_canonical_collection_identity_and_snapshot_keep_census_and_source_documents(
    tmp_path,
    monkeypatch,
    unavailable,
):
    from radar_backend.adapters import twitch_candidates, twitch_snapshot
    from radar_backend.state.validation import (
        validate_persisted_discovery,
        validate_persisted_mapping,
    )

    registry, dates = tmp_path / "registry.json", tmp_path / "dates.json"
    dump(registry, {"schema_version": 1, "observations": {"1": badge()}})
    dump(dates, {"schema_version": 1, "records": {}})
    original_files = {path: path.read_bytes() for path in (registry, dates)}
    catalog = {
        "version": 2,
        "generated_at": STAMP,
        "count": 1,
        "games": [
            {
                "appid": 100,
                "name": "Different Steam title",
                "followers": 5200,
                "release_start": "2026-10-01",
                "release_end": "2026-10-01",
                "release_precision": "day",
                "release_date_timezone": "Asia/Taipei",
            }
        ],
    }
    before = deepcopy(catalog)
    client = IdentityClient(unavailable=unavailable)
    monkeypatch.setattr(twitch_candidates, "datetime", FrozenDateTime)
    payload = twitch_candidates.collect_candidates(
        client_id="fake-client",
        client_secret="fake-secret",
        client=client,
        now=NOW,
        registry_path=registry,
        release_dates_path=dates,
        include_release_hints=False,
        steam_catalog=catalog,
        monotonic=lambda: 0,
    )
    assert payload["coverage"]["collection_complete"] is True
    row = payload["candidate_games"][0]
    assert row["viewer_count"] == 9021 and row["streamer_count"] == 3
    assert row["game_name"] == "Game 1"
    sources = payload["tracking_state"]["games"]["1"]["tracking_sources"]
    assert sources["twitch_new"]["status"] == "active"
    mapping = validate_persisted_mapping(payload["steam_mapping_state"])
    discovery = validate_persisted_discovery(payload["steam_discovery_state"])
    if unavailable:
        assert mapping["games"]["100"]["status"] == "pending"
        assert discovery["games"]["1"]["status"] == "unavailable"
        assert row["steam_matches"] == []
        assert "steam:100" not in sources
    else:
        assert mapping["games"]["100"]["status"] == "matched"
        assert mapping["games"]["100"]["twitch_game_id"] == "1"
        assert discovery["games"]["1"]["steam_appids"] == ["100"]
        assert sources["steam:100"]["status"] == "active"
        assert row["steam_matches"][0]["name"] == "Different Steam title"
    frontend = tmp_path / "frontend"
    frozen_payload = deepcopy(payload)
    relative = twitch_snapshot.store_snapshot(payload, frontend)
    latest = json.loads((frontend / "data/twitch_live.json").read_text())
    hour = json.loads((frontend / relative).read_text())["hours"][STAMP]
    assert (
        latest["candidate_games"][0]["viewer_count"]
        == hour["games"][0]["viewer_count"]
        == 9021
    )
    assert payload == frozen_payload and catalog == before
    assert {path: path.read_bytes() for path in original_files} == original_files
    assert not (frontend / "data/twitch_collection_status.json").exists()
