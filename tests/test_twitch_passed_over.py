"""The hourly record of games a scan passed over (data/twitch_passed_over/)."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from radar_backend.adapters import twitch_candidates as adapter
from radar_backend.domain.twitch_passed_over import KEEP_DAYS, PASSED_OVER_KEY, oldest_kept, validate_passed_over
from radar_backend.publication.twitch import publish_snapshot
from tests import database as fixtures
from tests.test_twitch_candidates import FakeClient, game, page, registry, stream
from tests.test_twitch_publication import LIVE, durable_payload, later_payload
from tests.test_twitch_tracking_storage import tracking_state

NOW = datetime(2026, 9, 28, 17, tzinfo=timezone.utc)
FILE = "data/twitch_passed_over/2026-09-29.json"
pytestmark = pytest.mark.usefixtures("followers")


def at(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def lists(**changes):
    return {**{"seen": 4, "games": {"7": ["Old", "101", at(90)], "8": ["Small", None, None]},
               "skipped": [["7", 1]], "below": [["8", 3, 900, 2]], "measured": [[2, 9000], [3, 900]]}, **changes}


def collect(tmp_path, monkeypatch, responses, dates, **options):
    def hints(client, games, now, **kwargs):
        return {str(row["igdb_id"]): {"source": "IGDB", "checked_at": at(0), "first_release_date": dates[str(row["igdb_id"])],
                                      "confirms_twitch_new_badge": False} for row in games if str(row["igdb_id"]) in dates}, "ok"
    monkeypatch.setattr(adapter, "release_hints", hints)
    client = FakeClient(responses)
    result = adapter.collect_candidates(client_id="test", client_secret="test", client=client, now=NOW,
                                        registry_path=registry(tmp_path), **options)
    assert not client.responses
    return result


def test_a_scan_keeps_old_games_ranks_and_new_games_below_the_gate(tmp_path, monkeypatch):
    result = collect(tmp_path, monkeypatch, [
        ("games/top", page([game("509658"), game(1, "101"), game(2, "102")], "second")),
        ("streams", page([stream(2, 20, 9000)])),
        # The directory moved between the pages: a repeated game keeps its first place.
        ("games/top", page([game(1, "101"), game(5), game(3, "103"), game(4)])),
        # Over the gate without release evidence: a candidate, not a passed-over game.
        ("streams", page([stream(5, 50, 7000)])),
        ("streams", page([stream(3, 30, 400), stream(3, 31, 100)])),
        ("streams", page([stream(4, 40, 50)])),
    ], {"101": at(300), "102": at(5), "103": at(2)})
    value = result[PASSED_OVER_KEY]
    assert "5" in result["pending_verification"]
    # Just Chatting (rank 1) is not a game: it is on neither list.
    assert value == {
        "seen": 6,
        "games": {"1": ["Game 1", "101", at(300)], "3": ["Game 3", "103", at(2)], "4": ["Game 4", None, None]},
        "skipped": [["1", 2]],
        "below": [["3", 5, 500, 2], ["4", 6, 50, 1]],
        "measured": [[3, 9000], [4, 7000], [5, 500], [6, 50]],
    }
    validate_passed_over(value)


def test_a_followed_game_below_the_gate_is_not_passed_over(tmp_path, monkeypatch):
    result = collect(tmp_path, monkeypatch, [
        ("games/top", page([game(1, "101")])), ("streams", page([stream(1, 10, 900)])),
    ], {"101": at(5)}, tracking_state=tracking_state(at="2026-09-28T16:00:00Z"))
    assert [row["game_id"] for row in result["tracked_games"]] == ["1"]
    assert result[PASSED_OVER_KEY]["below"] == [] and result[PASSED_OVER_KEY]["measured"] == [[1, 900]]


def test_each_hour_joins_its_day_and_stays_out_of_the_live_file(production, tmp_path):
    first, second = durable_payload(), later_payload()
    first[PASSED_OVER_KEY] = lists()
    second[PASSED_OVER_KEY] = lists(games={"9": ["Later", "103", at(1)]}, skipped=[["9", 4]], below=[], measured=[])
    for payload in (first, second):
        publish_snapshot(payload, fixtures.workspace(tmp_path))
    day = fixtures.stored_json(production, FILE)
    assert list(day["hours"]) == ["2026-09-28T16:00:00Z", "2026-09-28T18:00:00Z"]
    assert set(day["games"]) == {"7", "8", "9"} and day["date"] == "2026-09-29"
    assert day["hours"]["2026-09-28T16:00:00Z"] == {key: value for key, value in lists().items() if key != "games"}
    assert PASSED_OVER_KEY not in fixtures.stored_json(production, LIVE)
    assert PASSED_OVER_KEY not in json.dumps(fixtures.stored_json(production, "data/twitch_history/2026-09-29.json", fixtures.VIEWS))
    # Publishing the same hour again changes nothing.
    head = fixtures.head(production)["manifest_digest"]
    publish_snapshot(second, fixtures.workspace(tmp_path))
    assert fixtures.head(production)["manifest_digest"] == head


def test_a_collection_without_the_lists_publishes_as_before(production, tmp_path):
    publish_snapshot(durable_payload(), fixtures.workspace(tmp_path))
    assert FILE not in fixtures.stored(production)


def test_only_day_files_past_the_limit_are_removed(production, tmp_path):
    folder, empty = "data/twitch_passed_over/", {"games": {}, "hours": {}}
    kept, gone = oldest_kept("2026-09-29"), "2026-07-31"
    assert (kept, KEEP_DAYS) == ("2026-08-01", 60)
    fixtures.commit(production, {f"{folder}{name}.json": empty for name in (kept, gone, "0-notes")})
    payload = durable_payload()
    payload[PASSED_OVER_KEY] = lists()
    publish_snapshot(payload, fixtures.workspace(tmp_path))
    names = {path for path in fixtures.stored(production) if path.startswith(folder)}
    assert names == {FILE, f"{folder}{kept}.json", f"{folder}0-notes.json"}


@pytest.mark.parametrize("broken", [
    lists(seen=2), lists(skipped=[["7", 1], ["7", 2]]), lists(below=[["8", 3, 900]]), lists(below=[["8", 3, -1, 2]]),
    lists(skipped=[["6", 1]]), lists(games={"7": ["Old", "101", None]}), lists(measured=[[2, 9000, 5]]),
    lists(channels=["someone"]), lists(games={"7": ["Old", "101", {"user": 1}], "8": ["Small", None, None]}),
])
def test_anything_but_names_ranks_and_totals_is_left_out_without_losing_the_census(production, tmp_path, capsys, broken):
    payload = durable_payload()
    payload[PASSED_OVER_KEY] = deepcopy(broken)
    publish_snapshot(payload, fixtures.workspace(tmp_path))
    assert "were not recorded" in capsys.readouterr().out
    assert FILE not in fixtures.stored(production)
    assert fixtures.stored_json(production, LIVE)["generated_at"] == payload["generated_at"]
