from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from radar_backend.adapters.twitch_audience import attach_filtered_audience
from radar_backend.adapters.twitch_candidates import category_metrics, PageReader
from radar_backend.domain.twitch_audience import audience_detail
from radar_backend.state.twitch_series import project_series
from radar_backend.adapters.twitch_snapshot import store_snapshot
from tests.test_twitch_audience import resolver
from tests.test_twitch_candidates import FakeClient, page, stream
from tests.test_twitch_tracking_storage import tracked_snapshot

# The follower totals of the last 24 hours are one database document.
pytestmark = pytest.mark.usefixtures("followers")


def test_regional_census_uses_latest_deduplicated_broadcast_language():
    client = FakeClient([
        ('streams', page([stream(1, 1, 500), {**stream(1, 2, 1000), 'language': 'en'}], 'next')),
        ('streams', page([{**stream(1, 1, 600), 'language': 'en'}, stream(1, 3, 0),
                          {**stream(1, 4, 200), 'language': 'ZH-tw'},
                          {**stream(1, 5, 50), 'language': '', 'title': '中文直播'}])),
    ])
    result = category_metrics(PageReader(client, 10), '1')
    assert (result['viewer_count'], result['streamer_count']) == (1850, 5)
    assert result['streamer_counts_above_viewers'] == [4, 3, 3, 3]
    assert result['audience_regions']['zh'] == {
        'viewer_count': 200, 'streamer_count': 2, 'median_viewer_count': 100,
        'largest_stream_viewer_count': 200,
        'streamer_counts_above_viewers': [1, 1, 1, 1],
        'audience_detail': {'above': [1, 1], 'new': [0, 0, None], 'vtuber': [0, 0]},
    }
    assert '"user_id"' not in json.dumps(result)


def test_census_keeps_four_more_totals_and_no_word_of_a_channel():
    now = datetime.now(timezone.utc)

    def ago(minutes):
        return (now - timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')

    rows = [
        {**stream(1, 1, 500), 'language': 'en', 'started_at': ago(300), 'tags': ['English', 'ENVtuber'],
         'user_name': 'SecretName', 'title': 'secret title'},
        {**stream(1, 2, 31), 'started_at': ago(20), 'tags': ['中文', '虛擬主播']},
        {**stream(1, 3, 21), 'started_at': ago(90), 'tags': None},
        {**stream(1, 4, 20), 'language': 'ja', 'started_at': ago(10), 'tags': ['日本語', '新人VTuber']},
        {**stream(1, 5, 11), 'language': 'ko', 'started_at': 'not a time', 'tags': ['버튜버']},
        {**stream(1, 6, 10), 'language': '', 'started_at': ago(5), 'tags': ['PNGTuber']},
        {**stream(1, 7, 0), 'language': 'en', 'tags': []},
    ]
    result = category_metrics(PageReader(FakeClient([('streams', page(rows))]), 10), '1')
    # Above 10 and 20 viewers; live for under an hour (how many, their viewers,
    # their median); with a VTuber tag (how many, their viewers); by language.
    assert result['audience_detail'] == {
        'above': [5, 3], 'new': [3, 61, 20], 'vtuber': [4, 562],
        'languages': {'en': [2, 500], 'zh': [2, 52], 'ja': [1, 20], 'ko': [1, 11], 'other': [1, 10]},
    }
    assert list(result['audience_detail']['languages']) == ['en', 'zh', 'ja', 'ko', 'other']
    assert result['audience_regions']['zh']['audience_detail'] == {
        'above': [2, 2], 'new': [1, 31, 31], 'vtuber': [1, 31]}
    saved = json.dumps(result, ensure_ascii=False)
    assert not any(word in saved for word in (
        'SecretName', 'secret title', 'ENVtuber', '虛擬主播', '"started_at"', '"tags"', '"user_id"'))


def test_a_stream_is_new_for_its_first_hour_only():
    at = '2026-12-22T13:05:00Z'

    def new(started):
        return audience_detail([{'viewer_count': 7, 'language': 'en', 'started_at': started}], measured_at=at)['new']

    assert new('2026-12-22T12:05:01Z') == [1, 7, 7]
    assert new('2026-12-22T12:05:00Z') == [0, 0, None]
    # A channel that went live while the census ran is new too.
    assert new('2026-12-22T13:05:30Z') == [1, 7, 7]
    assert new('2026-12-22T20:35:00+08:00') == [1, 7, 7]
    # A time that cannot be read, or has no zone, is never guessed.
    assert new(None) == new('') == new('soon') == new('2026-12-22T13:00:00') == [0, 0, None]
    # An empty census has no block: a saved block always describes a channel.
    assert audience_detail([], measured_at=at) is None


@pytest.mark.parametrize('tags, expected', [
    (['Vtuber'], 1), (['English', 'ENVTuber'], 1), (['個人勢Vtuber'], 1), (['VStreamer'], 1), (['버튜버'], 1),
    (['バーチャルYouTuber'], 1), (['虛擬實況主'], 1), (['虚拟主播'], 1),
    (['PNGTuber'], 0), (['YouTuber', 'English'], 0), ([], 0), (None, 0), ('Vtuber', 0), ([None, 7], 0),
])
def test_vtuber_channels_are_told_by_their_tags(tags, expected):
    detail = audience_detail([{'viewer_count': 9, 'language': 'en', 'tags': tags}], measured_at='2026-12-22T13:05:00Z')
    assert detail['vtuber'] == [expected, 9 * expected]


def test_unknown_foreign_followers_do_not_hide_complete_chinese_median(tmp_path):
    lookup, network = resolver(tmp_path, [2000], max_calls=1)
    channels = [stream(1, 1, 100), {**stream(1, 2, 50), 'language': 'en'}, stream(1, 3, 9)]
    row = {'game_id': '1', 'viewer_count': 159}
    attach_filtered_audience([row], {'1': channels}, lookup)
    assert row['filtered_audience']['status'] == 'partial'
    chinese = row['audience_regions']['zh']
    assert (chinese['viewer_count'], chinese['streamer_count']) == (109, 2)
    assert chinese['filtered_audience']['status'] == 'complete'
    assert chinese['filtered_audience']['median_viewer_count'] == 100
    assert len(network.requests) == 1


def test_each_region_has_its_own_total_of_channels_up_to_10000_followers(tmp_path):
    lookup, network = resolver(tmp_path, [80_000, 9000, 3000])
    channels = [stream(1, 1, 500), {**stream(1, 2, 90), 'language': 'en'}, stream(1, 3, 40)]
    row = {'game_id': '1', 'viewer_count': 630}
    attach_filtered_audience([row], {'1': channels}, lookup)
    assert row['filtered_audience']['up_to_10000_followers'] == [2, 130]
    assert row['audience_regions']['zh']['filtered_audience']['up_to_10000_followers'] == [1, 40]
    # No lookup more than before: three channels, three totals.
    assert len(network.requests) == 3


def test_no_chinese_stream_is_observed_zero_with_no_invented_median(tmp_path):
    lookup, _ = resolver(tmp_path, [2000])
    row = {'game_id': '1', 'viewer_count': 100}
    attach_filtered_audience([row], {'1': [{**stream(1, 1, 100), 'language': 'en'}]}, lookup)
    chinese = row['audience_regions']['zh']
    assert chinese['viewer_count'] == chinese['streamer_count'] == 0
    assert chinese['filtered_audience']['status'] == 'complete'
    assert chinese['filtered_audience']['median_viewer_count'] is None


def regional_snapshot():
    payload = tracked_snapshot(100, 2, 50)
    payload['tracked_games'][0]['audience_regions'] = {
        'zh': {'viewer_count': 40, 'streamer_count': 1, 'median_viewer_count': 40}}
    return payload


def detailed_snapshot():
    # Worldwide 100 viewers on 2 channels (60 in English, 40 in Chinese).
    payload = regional_snapshot()
    row = payload['tracked_games'][0]
    row['streamer_counts_above_viewers'] = [2, 1, 0, 0]
    row['audience_detail'] = {'above': [2, 2], 'new': [1, 40, 40], 'vtuber': [1, 60],
                              'languages': {'en': [1, 60], 'zh': [1, 40]}}
    row['audience_regions']['zh'].update(
        streamer_counts_above_viewers=[1, 0, 0, 0],
        audience_detail={'above': [1, 1], 'new': [1, 40, 40], 'vtuber': [0, 0]})
    return payload


def test_the_new_totals_reach_the_hour_and_the_month_but_not_the_heat_file(tmp_path):
    payload = detailed_snapshot()
    expected = deepcopy(payload['tracked_games'][0])
    daily = store_snapshot(payload, tmp_path)
    project_series(tmp_path, daily)
    raw = json.loads((tmp_path / daily).read_text())['hours']['2026-09-28T16:00:00Z']['games'][0]
    hour = json.loads((tmp_path / 'data/twitch_series/1/2026-09.json').read_text())['hours']['2026-09-28T16:00:00Z']
    assert raw['audience_detail'] == hour['audience_detail'] == expected['audience_detail']
    assert raw['audience_regions'] == hour['audience_regions'] == expected['audience_regions']
    # The stream-planning pages load the heat file: it stays as small as it was.
    heat = json.loads((tmp_path / 'data/twitch_series/1/2026-09-heat.json').read_text())['hours']['2026-09-28T16:00:00Z']
    assert 'audience_detail' not in heat and 'audience_detail' not in heat['audience_regions']['zh']


@pytest.mark.parametrize('change', [
    # Above 20 cannot exceed above 10, the channels, or fall under the count above 30.
    {'above': [2, 3]}, {'above': [3, 2]}, {'above': [2, 1]}, {'above': [2]}, {'above': [2, 2.0]},
    {'new': [1, 40]}, {'new': [0, 5, None]}, {'new': [1, 40, None]}, {'new': [1, 40, 41]}, {'new': [3, 40, 10]},
    {'new': [1, 101, 101]}, {'new': [1, 40, float('nan')]},
    {'vtuber': [0, 1]}, {'vtuber': [3, 60]}, {'vtuber': [1, 101]}, {'vtuber': [True, 60]},
    # The languages add up to the whole census.
    {'languages': {'en': [2, 99]}}, {'languages': {'en': [1, 100]}}, {'languages': {'en': [1, 60], 'zh': [0, 40]}},
    {'languages': {'en': [1, 60], '': [1, 40]}}, {'languages': [['en', 2, 100]]},
    # Nothing else may ride along, least of all a streamer's own words.
    {'tags': ['Vtuber']},
])
def test_impossible_new_totals_cannot_be_saved(tmp_path, change):
    payload = detailed_snapshot()
    payload['tracked_games'][0]['audience_detail'].update(change)
    with pytest.raises(ValueError, match='Invalid audience detail'):
        store_snapshot(payload, tmp_path)


def test_new_totals_need_every_part_and_a_channel(tmp_path):
    payload = detailed_snapshot()
    del payload['tracked_games'][0]['audience_detail']['languages']
    with pytest.raises(ValueError, match='Invalid audience detail'):
        store_snapshot(payload, tmp_path)
    empty = tracked_snapshot(0, 0, None)
    empty['tracked_games'][0]['audience_detail'] = {
        'above': [0, 0], 'new': [0, 0, None], 'vtuber': [0, 0], 'languages': {}}
    with pytest.raises(ValueError, match='Invalid audience detail'):
        store_snapshot(empty, tmp_path)


@pytest.mark.parametrize('change', [
    {'above': [1, 0]}, {'new': [2, 40, 20]}, {'vtuber': [1, 41]}, {'languages': {'zh': [1, 40]}},
])
def test_impossible_chinese_new_totals_cannot_be_saved(tmp_path, change):
    payload = detailed_snapshot()
    payload['tracked_games'][0]['audience_regions']['zh']['audience_detail'].update(change)
    with pytest.raises(ValueError, match='Invalid Chinese audience detail'):
        store_snapshot(payload, tmp_path)


def test_candidate_and_tracked_new_totals_must_agree(tmp_path):
    payload = detailed_snapshot()
    payload['candidate_games'] = deepcopy(payload['tracked_games'])
    payload['candidate_games'][0]['audience_detail']['vtuber'] = [0, 0]
    with pytest.raises(ValueError, match='disagree'):
        store_snapshot(payload, tmp_path)


def test_regions_survive_daily_and_monthly_projection_and_archive_summary(tmp_path):
    payload = regional_snapshot()
    row = payload['tracked_games'][0]
    row['streamer_counts_above_viewers'] = [2, 1, 0]
    row['largest_stream_viewer_count'] = 60
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0, 0]
    daily = store_snapshot(payload, tmp_path)
    project_series(tmp_path, daily)
    raw = json.loads((tmp_path / daily).read_text())['hours']['2026-09-28T16:00:00Z']['games'][0]
    chunk = json.loads((tmp_path / 'data/twitch_series/1/2026-09.json').read_text())
    assert chunk['hours']['2026-09-28T16:00:00Z']['audience_regions'] == raw['audience_regions']
    assert chunk['hours']['2026-09-28T16:00:00Z']['streamer_counts_above_viewers'] == raw['streamer_counts_above_viewers'] == [2, 1, 0]
    # The largest stream worldwide reaches the hour, the month and the heat file.
    assert chunk['hours']['2026-09-28T16:00:00Z']['largest_stream_viewer_count'] == raw['largest_stream_viewer_count'] == 60
    heat = json.loads((tmp_path / 'data/twitch_series/1/2026-09-heat.json').read_text())['hours']['2026-09-28T16:00:00Z']
    assert (heat['largest_stream_viewer_count'], heat['streamer_counts_above_viewers']) == (60, [2, 1, 0])
    assert heat['audience_regions']['zh']['streamer_counts_above_viewers'] == [1, 0, 0]
    game = json.loads((tmp_path / 'data/twitch_series/index.json').read_text())['games']['1']
    assert game['peak_viewer_count'] == 100
    assert game['audience_regions']['zh']['peak_viewer_count'] == 40
    assert game['audience_regions']['zh']['sample_count'] == 1
    before = chunk
    project_series(tmp_path, daily)
    assert json.loads((tmp_path / 'data/twitch_series/1/2026-09.json').read_text()) == before


@pytest.mark.parametrize('change', [
    {'viewer_count': 101}, {'streamer_count': 3}, {'viewer_count': True},
    {'streamer_count': 0}, {'median_viewer_count': float('nan')},
])
def test_invalid_regional_census_cannot_replace_saved_snapshot(tmp_path, change):
    payload = regional_snapshot()
    store_snapshot(payload, tmp_path)
    before = (tmp_path / 'data/twitch_live.json').read_bytes()
    payload['tracked_games'][0]['audience_regions']['zh'].update(change)
    with pytest.raises(ValueError, match='Chinese audience'):
        store_snapshot(payload, tmp_path)
    assert (tmp_path / 'data/twitch_live.json').read_bytes() == before


def test_candidate_and_tracked_regions_must_agree(tmp_path):
    payload = regional_snapshot()
    payload['candidate_games'] = deepcopy(payload['tracked_games'])
    payload['candidate_games'][0]['audience_regions']['zh']['viewer_count'] = 30
    with pytest.raises(ValueError, match='disagree'):
        store_snapshot(payload, tmp_path)


@pytest.mark.parametrize('largest', [49, 101, 60.0, None])
def test_impossible_largest_stream_cannot_be_saved(tmp_path, largest):
    # 100 viewers on 2 streams: the largest holds at least 50 and at most 100.
    payload = regional_snapshot()
    payload['tracked_games'][0]['largest_stream_viewer_count'] = largest
    with pytest.raises(ValueError, match='largest stream'):
        store_snapshot(payload, tmp_path)
    payload['tracked_games'][0]['largest_stream_viewer_count'] = 50
    store_snapshot(payload, tmp_path)


def test_viewer_tier_boundaries_and_impossible_counts(tmp_path):
    values = [0, 30, 31, 50, 51, 60, 61, 100, 101]
    client = FakeClient([('streams', page([stream(1, i, viewers) for i, viewers in enumerate(values, 1)]))])
    row = category_metrics(PageReader(client, 10), '1')
    assert row['streamer_counts_above_viewers'] == [7, 5, 3, 1]
    assert row['largest_stream_viewer_count'] == 101
    assert row['audience_regions']['zh']['streamer_counts_above_viewers'] == [7, 5, 3, 1]

    payload = regional_snapshot()
    row = payload['tracked_games'][0]
    row['streamer_counts_above_viewers'] = [1, 1, 0]
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0, 0]
    with pytest.raises(ValueError, match='Chinese viewer tiers'):
        store_snapshot(payload, tmp_path)


def test_hours_saved_with_three_tiers_stay_valid_beside_the_60_viewer_tier(tmp_path):
    payload = regional_snapshot()
    row = payload['tracked_games'][0]
    row['streamer_counts_above_viewers'] = [2, 1, 0, 0]
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0, 0, 0]
    store_snapshot(payload, tmp_path)
    # Hours saved before the 60-viewer tier keep their three counts.
    row['streamer_counts_above_viewers'] = [2, 1, 0]
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0, 0]
    store_snapshot(payload, tmp_path)
    # Both regions of one hour use the same tiers.
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0, 0, 0]
    with pytest.raises(ValueError, match='Chinese viewer tiers'):
        store_snapshot(payload, tmp_path)
    row['audience_regions']['zh']['streamer_counts_above_viewers'] = [1, 0]
    with pytest.raises(ValueError, match='Chinese viewer tiers'):
        store_snapshot(payload, tmp_path)
