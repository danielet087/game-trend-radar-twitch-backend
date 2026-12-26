"""Each launch is followed on its own: an Early Access start, the full release
after it, a demo or beta before a known launch. Between launches a game waits,
and the viewer threshold brings it back."""
from datetime import datetime, timedelta, timezone

import pytest

from radar_backend.adapters.steam_twitch_mapping import normalize_steam_catalog
from radar_backend.adapters.twitch_newness import timestamp
from radar_backend.adapters.twitch_tracking import (
    enroll_observation, enroll_steam_mapping, normalize_tracking_state, reconcile_steam_catalog,
    reconcile_tracking_entry,
)
from radar_backend.domain.steam_twitch_mapping import attach_early_access
from radar_backend.domain.twitch_candidates import apply_release_hint_rows
from radar_backend.domain.twitch_newness import SOURCE_RULES
from radar_backend.domain.twitch_tracking import awaiting_launch, record_tail
from tests.test_twitch_candidates import NOW, FakeClient, game, page, registry, stream, stub_hints
from tests.test_twitch_tracking import run

EA = NOW - timedelta(days=60)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def steam_mapping(early_access=None, release=EA, appid="100"):
    steam = {"steam_appid": appid, "release_at": timestamp(release), "name": "Early game", "tags": []}
    if early_access is not None:
        steam["early_access"] = early_access
    return {"status": "matched", "twitch_game_id": "1", "steam_appid": appid,
            "twitch_name": "Early game", "igdb_id": "101", "steam": steam}


def access(full=None, active=True):
    return {"active": active, "started_at": timestamp(EA), "full_release_at": timestamp(full) if full else None}


def steam_entry(at, early_access):
    state = normalize_tracking_state(None, at)
    entry = enroll_steam_mapping(state, steam_mapping(early_access), at)
    return state, entry


def hint_row(first, rows):
    return {"id": 101, "first_release_date": int(first.timestamp()), "release_dates": rows}


def release_row(moment, fmt="YYYYMMMMDD", status=None, category=None):
    row = {"date": int(moment.timestamp())}
    if fmt:
        row["date_format"] = {"format": fmt}
    if category is not None:
        row["category"] = category
    if status:
        row["status"] = {"name": status}
    return row


def hints_for(row):
    hints = {}
    apply_release_hint_rows([row], NOW, hints, datetime_type=datetime, timezone_type=timezone,
                            timedelta_type=timedelta, source_rules=SOURCE_RULES, timestamp=timestamp)
    return hints["101"]


def test_igdb_year_and_quarter_dates_are_not_launch_days():
    year_end = datetime(2027, 12, 31, tzinfo=timezone.utc)
    assert hints_for(hint_row(year_end, [release_row(year_end, "YYYY")]))["release_precision"] == "year"
    quarter = datetime(2027, 6, 30, tzinfo=timezone.utc)
    assert hints_for(hint_row(quarter, [release_row(quarter, None, category=4)]))["release_precision"] == "quarter"
    exact = datetime(2027, 2, 2, tzinfo=timezone.utc)
    hint = hints_for(hint_row(exact, [release_row(exact), release_row(exact, "YYYY")]))
    assert hint["release_precision"] == "day"
    # Rows read before precision was kept add nothing.
    assert "release_precision" not in hints_for({"id": 101, "first_release_date": int(exact.timestamp())})


def test_igdb_early_access_and_full_release_dates():
    full = datetime(2027, 9, 1, tzinfo=timezone.utc)
    hint = hints_for(hint_row(EA, [release_row(EA, status="Early Access"), release_row(full, status="Full Release"),
                                   release_row(full + DAY * 90, "YYYY", status="Full Release")]))
    assert (hint["early_access_at"], hint["full_release_at"]) == (timestamp(EA), timestamp(full))


def test_steam_early_access_waits_for_its_full_release_and_tracks_it():
    state, entry = steam_entry(EA + DAY, access())
    source = entry["tracking_sources"]["steam:100"]
    assert source["status"] == "active"
    reconcile_tracking_entry(entry, EA + DAY * 31)
    assert (entry["status"], entry["status_reason"]) == ("expired", "awaiting_full_release")
    assert awaiting_launch(entry) and "resumes_at" not in entry
    # Steam schedules the full release: tracking resumes two weeks before it.
    full = EA + DAY * 400
    source["early_access"] = access(full)
    reconcile_tracking_entry(entry, EA + DAY * 100)
    assert entry["resumes_at"] == timestamp(full - DAY * 14)
    reconcile_tracking_entry(entry, full - DAY * 14)
    assert (entry["status"], source["status_reason"]) == ("active", "steam_full_release_pending")
    reconcile_tracking_entry(entry, full + DAY)
    assert source["status_reason"] == "steam_recent_release"
    assert entry["expires_at"] == timestamp(full + DAY * 30)
    reconcile_tracking_entry(entry, full + DAY * 30)
    assert (entry["status"], entry["status_reason"]) == ("expired", "release_window_elapsed")


def test_full_release_years_later_enrolls_a_game_never_tracked_in_early_access():
    full = NOW + DAY * 5
    state = normalize_tracking_state(None, NOW)
    entry = enroll_steam_mapping(state, steam_mapping(access(full), release=NOW - DAY * 700), NOW)
    assert entry and entry["tracking_sources"]["steam:100"]["status_reason"] == "steam_full_release_pending"
    assert enroll_steam_mapping(normalize_tracking_state(None, NOW), steam_mapping(access(), release=NOW - DAY * 700),
                                NOW) is None


def test_catalog_early_access_reaches_the_steam_source():
    row = {"appid": 100, "name": "Early game", "followers": 10, "release_start": "2026-07-30",
           "release_end": "2026-07-30", "release_precision": "day", "release_date_timezone": "Asia/Taipei"}
    payload = {"version": 2, "generated_at": timestamp(NOW), "count": 1, "games": [row]}
    facts = {"games": {"100": {"early_access": access(), "price": None}, "200": {"early_access": "bad"}}}
    attach_early_access(payload, facts)
    catalog = normalize_steam_catalog(payload, NOW)
    assert catalog[0]["early_access"] == access()
    payload["games"][0]["early_access"] = {"active": "yes"}
    assert "early_access" not in normalize_steam_catalog(payload, NOW)[0]
    state, entry = steam_entry(EA + DAY, access())
    reconcile_steam_catalog(state, normalize_steam_catalog(attach_early_access(
        {**payload, "games": [dict(row, release_start="2026-07-30")]},
        {"games": {"100": {"early_access": access(EA + DAY * 400)}}}), NOW),
        {"games": {"100": {**steam_mapping(), "checked_at": timestamp(NOW)}}}, NOW)
    assert entry["tracking_sources"]["steam:100"]["early_access"]["full_release_at"] == timestamp(EA + DAY * 400)


def observation(at, viewers=8000, release=None, precision=None, verification="new", **launches):
    row = {"game_id": "1", "game_name": "Early game", "viewer_count": viewers,
           "verification": {"status": verification, "observed_at": timestamp(at),
                            "expires_at": timestamp(at + DAY)} if verification else {"status": "pending"}}
    if release is not None:
        row["release_evidence"] = {"first_release_date": timestamp(release), "checked_at": timestamp(at)}
        if precision:
            row["release_evidence"].update(release_precision=precision, early_access_at=None,
                                           full_release_at=None, **launches)
    return row


def test_a_demo_before_a_known_launch_pauses_until_the_launch_window():
    launch = NOW + DAY * 90
    state = normalize_tracking_state(None, NOW)
    entry = enroll_observation(state, observation(NOW, release=launch, precision="day"), NOW)
    assert (entry["status"], entry["status_reason"]) == ("active", "twitch_viewers")
    assert entry["expires_at"] == timestamp(NOW + DAY * 30)
    reconcile_tracking_entry(entry, NOW + DAY * 31)
    assert (entry["status"], entry["status_reason"]) == ("expired", "awaiting_launch")
    assert entry["resumes_at"] == timestamp(launch - DAY * 14)
    reconcile_tracking_entry(entry, launch - DAY * 14)
    assert (entry["status"], entry["status_reason"]) == ("active", "within_release_window")
    assert entry["expires_at"] == timestamp(launch + DAY * 30)


def test_a_placeholder_date_is_no_launch_and_the_game_waits():
    placeholder = datetime(2027, 12, 31, tzinfo=timezone.utc)
    state = normalize_tracking_state(None, NOW)
    entry = enroll_observation(state, observation(NOW, release=placeholder, precision="year"), NOW)
    assert entry["expires_at"] == timestamp(NOW + DAY * 30)
    reconcile_tracking_entry(entry, NOW + DAY * 31)
    assert (entry["status"], entry["status_reason"]) == ("expired", "awaiting_launch")
    assert "resumes_at" not in entry


def test_threshold_brings_back_a_waiting_game_but_cannot_stretch_a_launch():
    state, entry = steam_entry(EA + DAY, access())
    reconcile_tracking_entry(entry, EA + DAY * 45)
    assert awaiting_launch(entry)
    later = EA + DAY * 45
    # Not new by any evidence, and under the threshold: still waiting.
    assert enroll_observation(state, observation(later, viewers=6999, verification="not_new"), later,
                              revival=True) is entry
    assert entry["status"] == "expired"
    enroll_observation(state, observation(later, verification="not_new"), later, revival=True)
    assert (entry["status"], entry["status_reason"]) == ("active", "twitch_viewers")
    assert entry["expires_at"] == timestamp(later + DAY * 30)
    assert entry["tracking_sources"]["twitch_new"]["enrollment"]["source"] == "awaiting_launch"
    # A normal launch: a late hit inside its window does not extend it.
    launch = NOW - DAY * 5
    fresh = normalize_tracking_state(None, NOW)
    normal = enroll_observation(fresh, observation(NOW, release=launch, precision="day"), NOW)
    late = launch + DAY * 29
    enroll_observation(fresh, observation(late, release=launch, precision="day"), late)
    assert normal["expires_at"] == timestamp(launch + DAY * 30)
    assert "hit_until" not in normal["tracking_sources"]["twitch_new"]


def watched(at, viewers=900, largest=200, release=None):
    """An hour of a launched game: 700 people outside its largest stream unless said otherwise."""
    row = observation(at, viewers=viewers, release=release, precision="day" if release else None)
    if largest is not None:
        row["largest_stream_viewer_count"] = largest
    return row


def launched(days_ago=5):
    launch = NOW - DAY * days_ago
    state = normalize_tracking_state(None, NOW)
    entry = enroll_observation(state, watched(NOW, viewers=8000, largest=1000, release=launch), NOW)
    assert entry["expires_at"] == timestamp(launch + DAY * 30)
    return state, entry, launch


def test_a_still_watched_game_stays_on_record_after_its_launch_window():
    state, entry, launch = launched()
    source = entry["tracking_sources"]["twitch_new"]
    # Before the last three days of the window nothing is counted.
    early = launch + DAY * 20
    for step in range(8):
        enroll_observation(state, watched(early + HOUR * step, release=launch), early + HOUR * step)
    assert "tail_hits" not in source and entry["expires_at"] == timestamp(launch + DAY * 30)
    # Five watched hours are not enough; the sixth keeps it three more days.
    late = launch + DAY * 28
    for step in range(5):
        enroll_observation(state, watched(late + HOUR * step, release=launch), late + HOUR * step)
    assert source["tail_hits"] == 5 and entry["expires_at"] == timestamp(launch + DAY * 30)
    sixth = late + HOUR * 5
    enroll_observation(state, watched(sixth, release=launch), sixth)
    assert "tail_hits" not in source and "tail_hits_from" not in source
    assert entry["expires_at"] == timestamp(sixth + DAY * 3)
    assert (entry["status"], entry["status_reason"]) == ("active", "within_release_window")
    assert entry["last_observation"]["viewer_count"] == 900
    # Past day 30 its audience is what keeps it.
    reconcile_tracking_entry(entry, launch + DAY * 30 + HOUR)
    assert (entry["status"], entry["status_reason"]) == ("active", "twitch_viewers")
    # The saved state reads back as it is.
    assert normalize_tracking_state(state)["games"]["1"]["tracking_sources"]["twitch_new"] == source
    # Nobody watching any more: it ends when the kept days run out.
    reconcile_tracking_entry(entry, sixth + DAY * 3)
    assert (entry["status"], entry["status_reason"]) == ("expired", "release_window_elapsed")
    assert entry["expires_at"] == timestamp(sixth + DAY * 3)


@pytest.mark.parametrize("viewers, largest", [
    (5000, 4701),   # one big channel and 299 others
    (299, 0), (900, None), (900, 200.0), (None, 0),
])
def test_one_big_channel_or_a_thin_audience_keeps_nothing(viewers, largest):
    state, entry, launch = launched()
    late = launch + DAY * 28
    for step in range(12):
        row = watched(late + HOUR * step, viewers=viewers, largest=largest, release=launch)
        assert record_tail(entry, row, late + HOUR * step) is False
    assert "tail_hits" not in entry["tracking_sources"]["twitch_new"]
    reconcile_tracking_entry(entry, launch + DAY * 30)
    assert (entry["status"], entry["status_reason"]) == ("expired", "release_window_elapsed")


def test_watched_hours_have_to_add_up_within_three_days():
    state, entry, launch = launched()
    source = entry["tracking_sources"]["twitch_new"]
    start = launch + DAY * 27
    for step in range(5):
        assert record_tail(entry, watched(start + HOUR * step), start + HOUR * step) is False
    assert (source["tail_hits"], source["tail_hits_from"]) == (5, timestamp(start))
    # Three days after the first of them the count starts again.
    assert record_tail(entry, watched(start + DAY * 3), start + DAY * 3) is False
    assert (source["tail_hits"], source["tail_hits_from"]) == (1, timestamp(start + DAY * 3))
    # Still inside those three days, the sixth hour counts.
    for step in range(1, 5):
        record_tail(entry, watched(start + DAY * 3 + HOUR * step), start + DAY * 3 + HOUR * step)
    last = start + DAY * 6 - HOUR
    assert record_tail(entry, watched(last), last) is True
    assert (source["tail_started_at"], source["tail_until"]) == (timestamp(last), timestamp(last + DAY * 3))


def test_nothing_stays_on_record_past_ninety_days_after_its_launch():
    state, entry, launch = launched()
    at = launch + DAY * 27
    while at < launch + DAY * 90:
        enroll_observation(state, watched(at, release=launch), at)
        assert entry["status"] == "active", at
        at += HOUR
    assert entry["expires_at"] == timestamp(launch + DAY * 90)
    assert entry["tracking_sources"]["twitch_new"]["tail_started_at"] == timestamp(launch + DAY * 27 + HOUR * 5)
    # Day 90 ends it, however many still watch.
    for step in range(12):
        enroll_observation(state, watched(at + HOUR * step, viewers=60000, largest=9000, release=launch),
                           at + HOUR * step)
    assert (entry["status"], entry["status_reason"]) == ("expired", "release_window_elapsed")
    assert entry["expires_at"] == timestamp(launch + DAY * 90)


def test_a_steam_only_game_keeps_its_counted_hours_through_the_hourly_refresh():
    release = NOW - DAY * 28
    state = normalize_tracking_state(None, release + DAY)
    entry = enroll_steam_mapping(state, steam_mapping(release=release), release + DAY)
    for step in range(6):
        at = NOW + HOUR * step
        # The Steam catalog is applied every hour and rebuilds the source.
        enroll_steam_mapping(state, steam_mapping(release=release), at)
        enroll_observation(state, watched(at, viewers=700, largest=100, release=None) | {
            "verification": {"status": "pending"}}, at)
        assert entry["tracking_sources"]["steam:100"].get("tail_hits") == (step + 1 if step < 5 else None)
    assert set(entry["tracking_sources"]) == {"steam:100"}
    assert entry["expires_at"] == timestamp(NOW + HOUR * 5 + DAY * 3)
    enroll_steam_mapping(state, steam_mapping(release=release), NOW + HOUR * 6)
    assert entry["expires_at"] == timestamp(NOW + HOUR * 5 + DAY * 3)
    reconcile_tracking_entry(entry, release + DAY * 30 + HOUR)
    assert (entry["status"], entry["status_reason"]) == ("active", "steam_recent_release")
    reconcile_tracking_entry(entry, NOW + HOUR * 5 + DAY * 3)
    assert (entry["status"], entry["status_reason"]) == ("expired", "release_window_elapsed")


def test_an_early_access_game_is_measured_from_its_latest_launch():
    # Early Access 60 days ago, full release 10 days ago: only the full release's last days count.
    full = NOW - DAY * 10
    state, entry = steam_entry(EA + DAY, access(full))
    reconcile_tracking_entry(entry, NOW)
    assert record_tail(entry, watched(NOW), NOW) is False
    assert "tail_hits" not in entry["tracking_sources"]["steam:100"]
    late = full + DAY * 28
    assert record_tail(entry, watched(late), late) is False
    assert entry["tracking_sources"]["steam:100"]["tail_hits"] == 1


@pytest.mark.parametrize("hits", [0, 6, -1, "3", True, 2.0])
def test_a_saved_count_of_watched_hours_must_be_real(hits):
    state, entry, launch = launched()
    entry["tracking_sources"]["twitch_new"]["tail_hits"] = hits
    with pytest.raises(ValueError, match="tail hour count"):
        normalize_tracking_state(state)


def test_collection_counts_a_watched_hour_and_the_state_can_be_saved(tmp_path, monkeypatch):
    from radar_backend.adapters.twitch_candidates import collect_candidates
    from radar_backend.adapters.twitch_snapshot import store_snapshot

    launch = NOW - DAY * 28
    state = normalize_tracking_state(None, launch + DAY)
    entry = enroll_observation(state, observation(launch + DAY, release=launch, precision="day"), launch + DAY)
    entry["igdb_id"] = "101"
    state["updated_at"] = timestamp(NOW - HOUR)
    client = FakeClient([("games/top", page([game(1, "101")])),
                         ("streams", page([stream(1, 11, 400), stream(1, 12, 350), stream(1, 13, 50)]))])
    stub_hints(monkeypatch, {"101": timestamp(launch)})
    result = collect_candidates(client_id="test", client_secret="test", client=client, now=NOW,
                                registry_path=registry(tmp_path), tracking_state=state)
    assert not client.responses
    source = result["tracking_state"]["games"]["1"]["tracking_sources"]["twitch_new"]
    # 800 viewers, 400 of them outside the largest stream.
    assert (source["tail_hits"], source["tail_hits_from"]) == (1, timestamp(NOW))
    assert [row["game_id"] for row in result["tracked_games"]] == ["1"]
    assert result["tracked_games"][0]["tracking"]["tracking_sources"]["twitch_new"]["tail_hits"] == 1
    assert store_snapshot(result, tmp_path)


def test_collection_measures_a_waiting_game_and_revives_it_at_the_threshold(tmp_path, monkeypatch):
    state, entry = steam_entry(EA + DAY, access())
    entry["igdb_id"] = "101"
    state["updated_at"] = timestamp(NOW - DAY)
    client = FakeClient([("games/top", page([game(1, "101"), game(2, "102")])),
                         ("streams", page([stream(1, 11, 9000)])), ("streams", page([stream(2, 22, 100)]))])
    stub_hints(monkeypatch, {"101": timestamp(EA), "102": timestamp(NOW - DAY * 300)})
    from radar_backend.adapters.twitch_candidates import collect_candidates
    result = collect_candidates(client_id="test", client_secret="test", client=client, now=NOW,
                                registry_path=registry(tmp_path), tracking_state=state)
    revived = result["tracking_state"]["games"]["1"]
    assert (revived["status"], revived["status_reason"]) == ("active", "active_tracking_sources") or \
        (revived["status"], revived["status_reason"]) == ("active", "twitch_viewers")
    assert [row["game_id"] for row in result["tracked_games"]] == ["1"]
    assert result["candidate_games"] == []
    assert result["coverage"]["revived_game_ids"] == ["1"]
    assert result["coverage"]["awaiting_launch_count"] == 0


def test_collection_checks_igdb_for_waiting_games_outside_the_directory(tmp_path, monkeypatch):
    launch = NOW + DAY * 3
    state = normalize_tracking_state(None, NOW - DAY * 40)
    entry = enroll_observation(state, observation(NOW - DAY * 40), NOW - DAY * 40)
    entry["igdb_id"] = "101"
    reconcile_tracking_entry(entry, NOW - DAY)
    assert awaiting_launch(entry)
    batches = stub_hints(monkeypatch, {"101": timestamp(launch)})
    client = FakeClient([("games/top", page([])), ("games", page([game(1, "101")])), ("streams", page([]))])
    from radar_backend.adapters.twitch_candidates import collect_candidates
    result = collect_candidates(client_id="test", client_secret="test", client=client, now=NOW,
                                registry_path=registry(tmp_path), tracking_state=state)
    assert ["101"] in batches
    tracked = result["tracking_state"]["games"]["1"]
    # The hint stub knows no precision: the date is taken as exact, as before.
    assert (tracked["status"], tracked["status_reason"]) == ("active", "within_release_window")
    assert [row["game_id"] for row in result["tracked_games"]] == ["1"]
