"""A Twitch game matched to one Steam page is timed by Steam's exact Taiwan-store release."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from radar_backend.adapters import twitch_steam_release as adapter
from radar_backend.adapters.twitch_tracking import reconcile_tracking_entry
from radar_backend.domain import twitch_tracking as rules
from radar_backend.domain.twitch import CollectionDeadlineExceeded

NOW = datetime(2026, 12, 7, 6, tzinfo=timezone.utc)
ENROLLMENT = {"source": "igdb_first_release_date", "observed_at": "2026-10-18T21:16:41Z",
              "viewer_count": 14855, "min_viewers": 7000}


def paused(game_id="250378453", *, release="2027-03-31T00:00:00Z", precision="quarter", launches=None):
    """Vital Decisions on 2026-12-07: IGDB only knew the first quarter of 2027."""
    source = {"source": "twitch_new", "first_seen_at": "2026-10-18T21:16:41Z", "enrollment": ENROLLMENT,
              "status": "expired", "status_reason": "awaiting_launch", "release_at": release,
              "release_source": "igdb_first_release_date", "release_precision": precision,
              "launches": launches or {"early_access_at": None, "full_release_at": None},
              "expires_at": "2026-11-17T21:16:41Z", "last_seen_at": "2026-11-25T04:17:21Z",
              "updated_at": "2026-12-07T03:08:33Z"}
    entry = {"game_id": game_id, "game_name": "Vital Decisions", "status": "expired",
             "status_reason": "awaiting_launch", "first_seen_at": "2026-10-18T21:16:41Z",
             "enrollment": ENROLLMENT, "igdb_id": "415366", "tracking_sources": {"twitch_new": source}}
    reconcile_tracking_entry(entry, NOW)
    return entry


def ended():
    entry = paused("958726331", release="2026-09-03T00:00:00Z", precision="day")
    assert entry["tracking_sources"]["twitch_new"]["status_reason"] == "release_window_elapsed"
    return entry


def matched(game_id, appid, status="matched"):
    return {game_id: {"twitch_game_id": game_id, "status": status, "steam_appids": [appid] if appid else []}}


def apply(entry, steam):
    return adapter.apply_steam_release(entry, steam, NOW)


# The rule on one tracking entry.

def test_steam_exact_release_times_a_paused_quarter_dated_game():
    entry = paused()
    assert apply(entry, {"steam_appid": "4997850", "release_at": "2027-01-25T18:00:00Z"}) is True
    source = entry["tracking_sources"]["twitch_new"]
    assert source["release_at"] == "2027-01-25T18:00:00Z"
    assert source["release_source"] == "steam_taiwan_store" and source["release_precision"] == "day"
    assert source["steam_appid"] == "4997850"
    assert source["launches"] == {"early_access_at": None, "full_release_at": None}
    assert source["igdb_release"]["release_at"] == "2027-03-31T00:00:00Z"
    assert source["igdb_release"]["release_precision"] == "quarter"
    assert source["resumes_at"] == entry["resumes_at"] == "2027-01-11T18:00:00Z"
    assert entry["release_source"] == "steam_taiwan_store" and entry["status_reason"] == "awaiting_launch"


def test_steam_release_wins_over_a_different_igdb_day():
    entry = paused("501028374", release="2027-01-19T00:00:00Z", precision="day",
                   launches={"early_access_at": None, "full_release_at": "2027-01-19T00:00:00Z"})
    assert entry["tracking_sources"]["twitch_new"]["resumes_at"] == "2027-01-05T00:00:00Z"
    apply(entry, {"steam_appid": "3948460", "release_at": "2027-01-19T03:00:00Z"})
    source = entry["tracking_sources"]["twitch_new"]
    assert source["resumes_at"] == "2027-01-05T03:00:00Z"
    assert rules.launch_times("twitch_new", source) == [datetime(2027, 1, 19, 3, tzinfo=timezone.utc)]


def test_same_steam_release_changes_nothing():
    entry = paused()
    steam = {"steam_appid": "4997850", "release_at": "2027-01-25T18:00:00Z"}
    apply(entry, steam)
    before = deepcopy(entry)
    assert apply(entry, steam) is False and entry == before


def test_without_an_exact_steam_date_the_kept_igdb_release_returns():
    entry = paused()
    original = deepcopy(entry["tracking_sources"]["twitch_new"])
    apply(entry, {"steam_appid": "4997850", "release_at": "2027-01-25T18:00:00Z"})
    assert apply(entry, None) is True
    source = entry["tracking_sources"]["twitch_new"]
    for key in ("release_at", "release_source", "release_precision", "launches"):
        assert source[key] == original[key]
    assert "steam_appid" not in source and "igdb_release" not in source
    assert apply(entry, None) is False


def test_an_observed_igdb_release_only_refreshes_the_kept_copy():
    entry = paused()
    apply(entry, {"steam_appid": "4997850", "release_at": "2027-01-25T18:00:00Z"})
    reconcile_tracking_entry(entry, NOW, release_at="2027-02-15T00:00:00Z",
                             release_source="igdb_first_release_date", release_precision="day",
                             launches={"early_access_at": None, "full_release_at": "2027-02-15T00:00:00Z"})
    source = entry["tracking_sources"]["twitch_new"]
    assert source["release_at"] == "2027-01-25T18:00:00Z" and source["release_source"] == "steam_taiwan_store"
    assert source["igdb_release"]["release_at"] == "2027-02-15T00:00:00Z"
    assert source["igdb_release"]["release_precision"] == "day"
    assert source["resumes_at"] == "2027-01-11T18:00:00Z"


def test_igdb_timed_games_keep_the_existing_observation_update():
    entry = paused()
    reconcile_tracking_entry(entry, NOW, release_at="2027-02-15T00:00:00Z",
                             release_source="igdb_first_release_date", release_precision="day")
    source = entry["tracking_sources"]["twitch_new"]
    assert source["release_at"] == "2027-02-15T00:00:00Z" and "igdb_release" not in source


# Steam's Store Browse answer.

def browse(release, **item):
    return {"response": {"store_items": [{"appid": 4997850, "success": 1, "visible": True,
                                          "release": release, **item}]}}


@pytest.mark.parametrize("payload,expected", [
    (browse({"steam_release_date": 1800900000, "is_coming_soon": True, "coming_soon_display": "date_full"}),
     "2027-01-25T18:00:00Z"),
    (browse({"steam_release_date": 1788454819}), "2026-09-03T17:00:19Z"),
    (browse({"is_coming_soon": True, "custom_release_date_message": "Coming soon",
             "coming_soon_display": "text_comingsoon"}), None),
    (browse({"steam_release_date": 1800900000, "is_coming_soon": True, "coming_soon_display": "date_month"}), None),
    (browse({"steam_release_date": 1800900000}), None),
    (browse({"steam_release_date": True, "coming_soon_display": "date_full"}), None),
    (browse({"steam_release_date": 1788454819}, success=15, visible=False), None),
    ({"response": {"store_items": []}}, None),
    (None, None),
])
def test_store_browse_gives_only_an_exact_release(payload, expected):
    assert rules.store_browse_release(payload, "4997850", NOW) == expected


def test_store_lookup_asks_taiwan_without_redirects(monkeypatch):
    response = SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: browse(
        {"steam_release_date": 1800900000, "is_coming_soon": True, "coming_soon_display": "date_full"}))
    get = Mock(return_value=response)
    monkeypatch.setattr(adapter.requests, "get", get)
    assert adapter.steam_store_release("4997850", NOW, deadline=None, monotonic=lambda: 0) == "2027-01-25T18:00:00Z"
    url, = get.call_args.args
    assert url == adapter.STORE_BROWSE_URL and get.call_args.kwargs["allow_redirects"] is False
    assert '"country_code": "TW"' in get.call_args.kwargs["params"]["input_json"]


# Which games are timed, and how often Steam is asked.

def run(tracking, discovery, catalog=(), lookup=None, **kwargs):
    lookup = lookup or Mock(return_value="2027-01-25T18:00:00Z")
    report = adapter._application.apply_steam_release_dates(
        tracking, discovery, list(catalog), kwargs.pop("now", NOW), deadline=None, monotonic=lambda: 0,
        lookup=lookup, lookup_errors=(ValueError,), stop_errors=(CollectionDeadlineExceeded,),
        apply_steam_release=adapter.apply_steam_release, sources=adapter._sources,
        timestamp=adapter.timestamp, parse_timestamp=adapter.parse_timestamp,
        awaiting_reasons=rules.AWAITING_REASONS, **kwargs)
    return report, lookup


def test_catalog_release_needs_no_request():
    tracking = {"games": {"250378453": paused()}}
    catalog = [{"steam_appid": "4997850", "release_at": "2027-01-25T18:00:00Z"}]
    report, lookup = run(tracking, {"games": matched("250378453", "4997850")}, catalog)
    lookup.assert_not_called()
    assert report["catalog"] == 1 and report["changed_game_ids"] == ["250378453"]
    assert tracking["games"]["250378453"]["tracking_sources"]["twitch_new"]["release_source"] == "steam_taiwan_store"


def test_paused_game_outside_the_catalog_is_looked_up_once_a_day():
    tracking = {"games": {"250378453": paused()}}
    discovery = {"games": matched("250378453", "4997850")}
    report, lookup = run(tracking, discovery)
    lookup.assert_called_once()
    assert lookup.call_args.args == ("4997850", NOW)
    assert report["lookups"] == 1 and report["store"] == 1
    source = tracking["games"]["250378453"]["tracking_sources"]["twitch_new"]
    assert source["steam_release_check"] == {"steam_appid": "4997850", "checked_at": "2026-12-07T06:00:00Z",
                                             "release_at": "2027-01-25T18:00:00Z"}
    report, again = run(tracking, discovery, now=NOW + timedelta(hours=23))
    again.assert_not_called()
    assert report["changed_game_ids"] == []
    _, later = run(tracking, discovery, now=NOW + timedelta(hours=24))
    later.assert_called_once()


def test_steam_losing_its_exact_date_gives_igdb_back():
    tracking = {"games": {"250378453": paused()}}
    discovery = {"games": matched("250378453", "4997850")}
    run(tracking, discovery)
    run(tracking, discovery, lookup=Mock(return_value=None), now=NOW + timedelta(days=1))
    source = tracking["games"]["250378453"]["tracking_sources"]["twitch_new"]
    assert source["release_source"] == "igdb_first_release_date" and source["release_at"] == "2027-03-31T00:00:00Z"


def test_failed_lookup_keeps_timing_and_deadline_stops_further_lookups():
    tracking = {"games": {"1": paused("1"), "2": paused("2"), "3": paused("3")}}
    discovery = {"games": {**matched("1", "11"), **matched("2", "22"), **matched("3", "33")}}
    lookup = Mock(side_effect=[ValueError("bad"), CollectionDeadlineExceeded("late")])
    report, _ = run(tracking, discovery, lookup=lookup)
    assert lookup.call_count == 2
    assert report["lookup_failures"] == 1 and report["stop_reason"] == "deadline"
    assert report["changed_game_ids"] == []
    assert all("steam_release_check" not in entry["tracking_sources"]["twitch_new"]
               for entry in tracking["games"].values())


def test_lookups_per_run_are_capped():
    tracking = {"games": {str(n): paused(str(n)) for n in range(1, 5)}}
    discovery = {"games": {k: v for n in range(1, 5) for k, v in matched(str(n), str(n * 11)).items()}}
    report, lookup = run(tracking, discovery, lookup_limit=2)
    assert lookup.call_count == 2 and report["lookups"] == 2


@pytest.mark.parametrize("discovery", [
    {"games": matched("958726331", "2776270")},
])
def test_ended_games_outside_the_catalog_are_left_alone(discovery):
    tracking = {"games": {"958726331": ended()}}
    before = deepcopy(tracking)
    report, lookup = run(tracking, discovery)
    lookup.assert_not_called()
    assert tracking == before and report["changed_game_ids"] == []


@pytest.mark.parametrize("row", [
    {"status": "no_steam_link", "steam_appids": []},
    {"status": "matched", "steam_appids": ["1", "2"]},
    {"status": "pending", "steam_appids": ["4997850"]},
])
def test_only_one_matched_steam_page_times_a_game(row):
    tracking = {"games": {"250378453": paused()}}
    report, lookup = run(tracking, {"games": {"250378453": row}})
    lookup.assert_not_called()
    assert report["changed_game_ids"] == []


def test_collection_times_a_paused_matched_game_and_reports_it(tmp_path, monkeypatch):
    from radar_backend.adapters.twitch_candidates import collect_candidates
    from tests.test_twitch_candidates import FakeClient, game, observed, page, registry, stream
    from tests.test_twitch_steam_discovery_pipeline import discovery_state
    from tests.test_twitch_tracking_storage import tracking_state

    clock = datetime(2026, 9, 28, 17, tzinfo=timezone.utc)
    state = tracking_state()
    state["games"]["2"] = paused("2")
    discovery = discovery_state()
    discovery["games"].update(matched("2", "4997850"))
    catalog = {"version": 2, "generated_at": "2026-09-28T17:17:00Z", "count": 0, "games": []}
    monkeypatch.setattr("radar_backend.adapters.steam_twitch_mapping.refresh_mappings",
                        lambda *args, **kwargs: {"schema_version": 1, "updated_at": None, "games": {}})
    monkeypatch.setattr("radar_backend.adapters.twitch_steam_discovery.refresh_discoveries",
                        lambda *args, **kwargs: deepcopy(discovery))
    # Game 1 is tracked now and matched too; Steam has no exact date for it.
    lookup = Mock(side_effect=lambda appid, *args, **kwargs: {"4997850": "2027-01-25T18:00:00Z"}.get(appid))
    monkeypatch.setattr(adapter, "steam_store_release", lookup)
    client = FakeClient([("games/top", page([game(1, "200")])),
                         ("streams", page([stream(1, 11, 8000)]))])
    result = collect_candidates(client_id="test", client_secret="test", client=client, now=clock,
                                registry_path=registry(tmp_path, {"1": observed("new")}),
                                include_release_hints=False, steam_catalog=catalog,
                                tracking_state=state, steam_discovery_state=discovery)
    assert [call.args[0] for call in lookup.call_args_list] == ["100", "4997850"]
    source = result["tracking_state"]["games"]["2"]["tracking_sources"]["twitch_new"]
    assert source["release_source"] == "steam_taiwan_store" and source["release_at"] == "2027-01-25T18:00:00Z"
    assert result["steam_release_summary"]["changed_game_ids"] == ["2"]
