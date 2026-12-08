"""IGDB profiles of Twitch-only games: targets, rows, merge, fetch and publication."""
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from radar_backend.adapters.twitch_profiles import IGDB_URL, fetch_twitch_profiles
from radar_backend.application.collect_twitch import collect_observations
from radar_backend.domain.collection import CollectionInputs, TwitchCredentials
from radar_backend.domain.twitch_profiles import (
    FIELDS, PROFILES_KEY, build_profile, merge_profiles_state, normalize_profiles_state, profile_query,
    profile_targets, valid_profile,
)
from radar_backend.publication.twitch import publish_snapshot
from tests.test_backend_layers import MemoryInputs, request
from tests import database as fixtures
from tests.test_twitch_publication import durable_payload

NOW = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)
CHECKED = "2026-11-29T08:00:00Z"
# Azur Promilia as IGDB returns it (trimmed): PC and mobile out, PS5 still TBD.
AZUR = {
    "id": 292809, "name": "Azur Promilia", "url": "https://www.igdb.com/games/azur-promilia",
    "summary": "Azur Promilia is a fantasy world RPG with creature companionship.\n\nTake a daring leap.",
    "platforms": [{"id": 34, "name": "Android"}, {"id": 6, "name": "PC (Microsoft Windows)"},
                  {"id": 39, "name": "iOS"}, {"id": 167, "name": "PlayStation 5"}],
    "websites": [{"id": 1, "url": "https://azurpromilia.com/en/"}, {"id": 2, "url": "https://x.com/AzurPromilia"},
                 {"id": 3, "url": "https://play.google.com/store/apps/details?id=com.manjuu.azurpromilia"},
                 {"id": 4, "url": "https://apps.apple.com/jp/app/id1"}, {"id": 5, "url": "https://apps.apple.com/kr/app/id2"}],
    "cover": {"id": 452875, "url": "//images.igdb.com/igdb/image/upload/t_thumb/co9pfv.jpg"},
    "genres": [{"id": 31, "name": "Adventure"}, {"id": 12, "name": "Role-playing (RPG)"}],
    "themes": [{"id": 1, "name": "Action"}, {"id": 17, "name": "Fantasy"}],
    "involved_companies": [{"company": {"name": "Shanghai Manjuu"}, "developer": True, "publisher": False},
                           {"company": {"name": "Yostar Games"}, "developer": False, "publisher": True}],
    "release_dates": [
        {"human": "TBD", "platform": {"id": 167}, "date_format": {"format": "TBD"}, "release_region": {"region": "worldwide"}},
        {"date": 1795651200, "human": "Nov 26, 2026", "platform": {"id": 34}, "status": {"name": "Full Release"},
         "date_format": {"format": "YYYYMMDD"}, "release_region": {"region": "korea"}},
        {"date": 1795651200, "human": "Nov 26, 2026", "platform": {"id": 6}, "status": {"name": "Full Release"},
         "date_format": {"format": "YYYYMMDD"}, "release_region": {"region": "japan"}},
        {"date": 1798675200, "human": "Dec 31, 2026", "platform": {"id": 6},
         "date_format": {"format": "YYYYMMDD"}, "release_region": {"region": "europe"}},
    ],
    "artworks": [{"image_id": "ar3abc"}], "screenshots": [{"image_id": "scx1"}],
}


def tracked(status="active", *, igdb="292809", last_seen="2026-11-29T07:14:44Z", sources=None, matches=None):
    entry = {"game_id": "950735571", "game_name": "Azur Promilia", "status": status, "igdb_id": igdb,
             "last_seen_at": last_seen, "tracking_sources": sources or {"twitch_new": {}}}
    if matches is not None:
        entry["steam_matches"] = matches
    return entry


def state(**games):
    return {"schema_version": 1, "updated_at": CHECKED, "games": games}


def test_targets_are_tracked_games_without_a_listed_steam_page():
    tracking = {"games": {
        "950735571": tracked(),
        "1": tracked(igdb="11", sources={"twitch_new": {}, "steam:620": {}}),
        "2": tracked(igdb="12", matches=[{"steam_appid": "730"}]),
        "3": tracked(igdb="13", matches=[{"steam_appid": "999"}]),
        "4": tracked("expired", igdb="14", last_seen="2026-10-01T00:00:00Z"),
        "5": tracked("expired", igdb="15", last_seen="2026-08-01T00:00:00Z"),
        "6": tracked("excluded", igdb="16"),
        "7": tracked(igdb=None),
    }}
    catalog = {"version": 2, "games": [{"appid": 620}, {"appid": 730}]}
    # A matched Steam AppID without a Steam page here still needs this page.
    assert profile_targets(tracking, catalog, NOW) == {"950735571": "292809", "3": "13", "4": "14"}
    assert profile_targets(None, catalog, NOW) == {}


def test_profile_holds_the_simple_game_page_fields():
    profile = build_profile(deepcopy(AZUR), "950735571", CHECKED)
    assert valid_profile("950735571", profile)
    assert profile["name"] == "Azur Promilia" and profile["name_zh_tw"] is None
    assert profile["summary"].startswith("Azur Promilia is a fantasy") and "\n\n" in profile["summary"]
    assert profile["summary_source"] == "igdb_summary"
    assert (profile["cover_image_id"], profile["art_image_id"]) == ("co9pfv", "ar3abc")
    assert [item["id"] for item in profile["platforms"]] == [6, 34, 39, 167]
    assert profile["first_release_date"] == "2026-11-26"
    # Each platform's earliest release, then the platforms with no date yet.
    assert [(item["platform_id"], item["date"], item["precision"]) for item in profile["releases"]] == [
        (6, "2026-11-26", "day"), (34, "2026-11-26", "day"), (167, None, "unknown")]
    assert profile["websites"] == [
        {"kind": "official", "url": "https://azurpromilia.com/en/"},
        {"kind": "google_play", "url": "https://play.google.com/store/apps/details?id=com.manjuu.azurpromilia"},
        {"kind": "app_store", "url": "https://apps.apple.com/jp/app/id1"}]
    assert (profile["developers"], profile["publishers"]) == (["Shanghai Manjuu"], ["Yostar Games"])
    assert profile["genres"] == ["Adventure", "Role-playing (RPG)"] and profile["themes"] == ["Action", "Fantasy"]
    assert profile["content_withheld"] is False and profile["updated_at"] == CHECKED


def test_traditional_title_storyline_fallback_and_adult_content():
    row = {**deepcopy(AZUR), "summary": "", "storyline": "A long story " * 200,
           "game_localizations": [{"name": "蔚蓝星原", "region": {"identifier": "zh-CN"}},
                                  {"name": "蔚藍星原", "region": {"identifier": "zh-TW"}}]}
    profile = build_profile(row, "950735571", CHECKED)
    assert profile["name_zh_tw"] == "蔚藍星原"
    assert profile["summary_source"] == "igdb_storyline" and profile["summary"].endswith("…")
    assert len(profile["summary"]) <= 1201 and valid_profile("950735571", profile)
    row = {**deepcopy(AZUR), "alternative_names": [{"name": "蔚藍星原：旅謠", "comment": "Traditional Chinese title"},
                                                   {"name": "非官方", "comment": "Unofficial Chinese title"}]}
    assert build_profile(row, "950735571", CHECKED)["name_zh_tw"] == "蔚藍星原：旅謠"
    adult = build_profile({**deepcopy(AZUR), "themes": [{"name": "Erotic"}, {"name": "Fantasy"}]}, "950735571", CHECKED)
    assert adult["content_withheld"] is True and adult["themes"] == ["Fantasy"]
    assert (adult["summary"], adult["cover_image_id"], adult["art_image_id"]) == (None, None, None)
    assert valid_profile("950735571", adult)
    assert build_profile({"id": 1}, "1", CHECKED) is None and build_profile(None, "1", CHECKED) is None


def test_dates_follow_igdb_precision_and_only_https_sites_count():
    row = {"id": 5, "name": "Later", "release_dates": [
        {"date": 1806451200, "platform": {"id": 6}, "date_format": {"format": "YYYYQ2"}},
        {"date": 1830211200, "platform": {"id": 167}, "date_format": {"format": "YYYY"}},
        {"date": 1830211200, "platform": {"id": 130}, "date_format": {"format": "unexpected"}}],
        "websites": [{"url": "http://example.com"}, {"url": "https://user:pw@example.com"},
                     {"url": "https://store.steampowered.com/app/1/"}, {"url": "https://store.steampowered.com/app/2/"},
                     {"url": "https://www.nintendo.com/us/store/products/x/"}, {"url": "https://en.wikipedia.org/wiki/X"}]}
    profile = build_profile(row, "5", CHECKED)
    assert [(item["platform_id"], item["precision"]) for item in profile["releases"]] == [
        (6, "quarter"), (167, "year"), (130, "unknown")]
    assert profile["first_release_date"] is None
    assert profile["websites"] == [{"kind": "steam", "url": "https://store.steampowered.com/app/1/"},
                                   {"kind": "nintendo", "url": "https://www.nintendo.com/us/store/products/x/"}]
    # The links keep one Steam page; the products IGDB lists are all kept.
    assert profile["steam_appids"] == [1, 2]
    assert valid_profile("5", profile)


def test_profile_lists_every_steam_product_igdb_names():
    def appids(*urls):
        return build_profile({"id": 7, "name": "G", "websites": [{"url": url} for url in urls]}, "7", CHECKED)["steam_appids"]
    assert appids() == [] and build_profile(deepcopy(AZUR), "950735571", CHECKED)["steam_appids"] == []
    # Regional or titled links to one product are one product; an http link still names it.
    assert appids("https://store.steampowered.com/app/3669200/Guildrun/", "http://store.steampowered.com/app/3669200",
                  "https://store.steampowered.com/app/3669200/?l=tchinese") == [3669200]
    assert appids("https://store.steampowered.com/app/20/", "https://store.steampowered.com/app/3/Demo/") == [3, 20]
    # Community hubs, bundles and other hosts are not Store products.
    assert appids("https://steamcommunity.com/app/5/", "https://store.steampowered.com/bundle/6/",
                  "https://store.steampowered.com.evil.example/app/7/", "https://example.com/?u=store.steampowered.com/app/8") == []


def test_profiles_fetched_before_steam_products_stay_valid():
    profile = build_profile(deepcopy(AZUR), "950735571", CHECKED)
    older = {key: value for key, value in profile.items() if key != "steam_appids"}
    assert valid_profile("950735571", older)
    for appids in ([2, 1], [1, 1], [0], ["1"], "1", [True], list(range(1, 40))):
        assert not valid_profile("950735571", {**profile, "steam_appids": appids})
    assert not valid_profile("950735571", {**profile, "other": 1})
    state = normalize_profiles_state({"schema_version": 1, "updated_at": CHECKED, "games": {"950735571": older}})
    assert state["games"] == {"950735571": older}


def test_merge_keeps_unchanged_profiles_and_never_rolls_back():
    first = build_profile(deepcopy(AZUR), "950735571", "2026-11-29T07:00:00Z")
    published = merge_profiles_state(None, state(**{"950735571": first}))
    assert published["games"]["950735571"] == first and published["updated_at"] == CHECKED
    # The next hour fetches the same content: nothing changes, not even the dates.
    same = build_profile(deepcopy(AZUR), "950735571", "2026-11-29T09:00:00Z")
    later = {**state(**{"950735571": same}), "updated_at": "2026-11-29T09:00:00Z"}
    assert merge_profiles_state(published, later) == published
    # A newer, different fetch replaces it; an older one never does.
    changed = build_profile({**deepcopy(AZUR), "summary": "New copy."}, "950735571", "2026-11-29T09:00:00Z")
    newer = merge_profiles_state(published, {**later, "games": {"950735571": changed}})
    assert newer["games"]["950735571"]["summary"] == "New copy." and newer["updated_at"] == "2026-11-29T09:00:00Z"
    stale = build_profile({**deepcopy(AZUR), "summary": "Old copy."}, "950735571", "2026-11-29T08:30:00Z")
    assert merge_profiles_state(newer, {**later, "games": {"950735571": stale}}) == newer
    # A failed or partial fetch keeps what is published; untracked games leave.
    assert merge_profiles_state(newer, state()) == newer
    tracking = {"games": {"950735571": tracked("excluded")}}
    assert merge_profiles_state(newer, state(), tracking)["games"] == {}


def test_malformed_entries_are_dropped_instead_of_stopping_publication():
    good = build_profile(deepcopy(AZUR), "950735571", CHECKED)
    bad = dict(good)  # filed under another game's ID
    extra = {**good, "twitch_game_id": "2", "price": 10}
    assert normalize_profiles_state(state(**{"950735571": good, "1": bad, "2": extra}))["games"] == {"950735571": good}
    assert normalize_profiles_state({"games": []}) == {"schema_version": 1, "updated_at": None, "games": {}}
    assert merge_profiles_state("not json", state(**{"950735571": good}))["games"] == {"950735571": good}


class Response:
    def __init__(self, value, status=200):
        self.value, self.status_code = value, status

    def raise_for_status(self):
        if self.status_code >= 400:
            error = RuntimeError("http")
            error.response = self
            raise error

    def json(self):
        return self.value


class Client:
    def __init__(self, client_id, client_secret, *, timeout_seconds, responses):
        self.client_id, self.access_token, self.calls, self.responses = client_id, None, [], responses
        self.session = self

    def authenticate(self):
        self.access_token = "token"

    def post(self, url, *, data, headers, timeout):
        self.calls.append((url, data, headers))
        return self.responses.pop(0)


def profile_payload():
    return {"generated_at": CHECKED, "tracking_state": {"games": {"950735571": tracked()}}}


def test_fetch_reads_igdb_once_and_fails_softly(caplog):
    clients = []

    def factory(*args, **kwargs):
        clients.append(Client(*args, **kwargs, responses=[Response([deepcopy(AZUR)])]))
        return clients[-1]

    result = fetch_twitch_profiles(profile_payload(), {"games": []}, TwitchCredentials("id", "secret"),
                                   client_factory=factory)
    assert list(result["games"]) == ["950735571"] and result["updated_at"] == CHECKED
    (url, query, headers), = clients[0].calls
    assert url == IGDB_URL and query == profile_query(["292809"]) and FIELDS in query
    assert headers == {"Client-ID": "id", "Authorization": "Bearer token"}
    # Nothing to look up: no client at all.
    assert fetch_twitch_profiles({"generated_at": CHECKED}, None, TwitchCredentials("id", "secret"),
                                 client_factory=lambda *a, **k: pytest.fail("no request")) is None
    for response in (Response({"message": "x"}, 429), Response({"not": "a list"})):
        failed = fetch_twitch_profiles(profile_payload(), None, TwitchCredentials("id", "secret"),
                                       client_factory=lambda *a, **k: Client(*a, **k, responses=[response]))
        assert failed is None
    assert "secret" not in caplog.text and "token" not in caplog.text and "429" in caplog.text


def test_collection_adds_profiles_only_from_its_profiler():
    measurement = {"coverage": {"collection_complete": True}, "generated_at": CHECKED}
    calls = []

    def profiler(payload, catalog, credentials):
        calls.append((payload, catalog, credentials.client_id))
        return state()

    inputs = MemoryInputs(CollectionInputs({"games": {}}, {"games": [{"appid": 1}]}, None, None))
    result = collect_observations(request(), TwitchCredentials("id", "secret"), input_store=inputs,
                                  collector=lambda **kwargs: dict(measurement), profiler=profiler)
    assert result[PROFILES_KEY] == state() and calls[0][1] == {"games": [{"appid": 1}]} and calls[0][2] == "id"
    revision = result["input_revision"]
    none = collect_observations(request(), TwitchCredentials("id", "secret"), input_store=inputs,
                                collector=lambda **kwargs: dict(measurement), profiler=lambda *args: None)
    assert PROFILES_KEY not in none and none["input_revision"] == revision
    assert PROFILES_KEY not in collect_observations(request(), TwitchCredentials("id", "secret"), input_store=inputs,
                                                    collector=lambda **kwargs: dict(measurement))


def test_publication_writes_profiles_in_the_same_commit_and_not_in_the_live_file(production, tmp_path):
    source = durable_payload()
    source["tracking_state"]["games"]["1"]["igdb_id"] = "292809"
    profile = build_profile(deepcopy(AZUR), "1", source["generated_at"])
    source[PROFILES_KEY] = {"schema_version": 1, "updated_at": source["generated_at"], "games": {"1": profile}}
    publish_snapshot(source, fixtures.workspace(tmp_path))
    assert {"data/twitch_profiles.json", "data/twitch_live.json"} <= fixtures.last_change(production)
    published = fixtures.stored_json(production, "data/twitch_profiles.json")
    assert published == {"schema_version": 1, "updated_at": source["generated_at"], "games": {"1": profile}}
    assert PROFILES_KEY not in fixtures.stored_json(production, "data/twitch_live.json")
    # The census still matches its receipt, so the receipt carries the revisions.
    assert fixtures.stored_json(production, "data/twitch_collection_status.json")["input_kind"] == "collection_inputs"
    # Publishing the same collection again leaves the file as it was.
    before = fixtures.stored(production)["data/twitch_profiles.json"]
    publish_snapshot(source, fixtures.workspace(tmp_path))
    assert fixtures.stored(production)["data/twitch_profiles.json"] == before
