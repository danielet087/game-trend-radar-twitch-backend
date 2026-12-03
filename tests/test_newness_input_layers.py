"""Release experiments and the collection input facades, offline."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from radar_backend.adapters import twitch_newness as newness
from radar_backend.domain import twitch_newness as rules
from radar_backend.state import twitch_newness as release_storage

NOW = datetime(2026, 9, 29, 12, tzinfo=timezone.utc)
AT = "2026-09-29T12:00:00Z"


@pytest.mark.parametrize("source,days", list(zip(rules.SOURCES, (14, 30))))
@pytest.mark.parametrize("seconds", (-1, 0, 1))
@pytest.mark.parametrize("offset", (timezone.utc, timezone(timedelta(hours=8))))
def test_source_windows_are_exact_and_never_confirm_badges(source, days, seconds, offset):
    release = (
        (NOW - timedelta(days=days) + timedelta(seconds=seconds)).astimezone(offset).isoformat()
    )
    result = rules.evaluate_date(release, AT, NOW, source=source)
    assert result["predicted_new"] is (seconds > 0)
    assert result["window_days"] == days
    assert result["confirms_twitch_new_badge"] is False
    assert result["status"] == "evaluated"


@pytest.mark.parametrize("source", rules.SOURCES)
@pytest.mark.parametrize(
    "age_seconds,known", [(-1, False), (0, True), (86399, True), (86400, False)]
)
def test_metadata_is_valid_for_a_half_open_24_hour_window(source, age_seconds, known):
    observed = rules.timestamp(NOW - timedelta(seconds=age_seconds))
    result = rules.evaluate_date("2027-09-29T12:00:00Z", observed, NOW, source=source)
    assert (result["status"] == "evaluated") is known
    if known:
        assert result["release_phase"] == "upcoming"
    else:
        assert result["predicted_new"] is None
        assert result["reason"] == "metadata_expired_or_future"


@pytest.mark.parametrize("value", [None, 5, True, {}, [], "", "2026-09-29", "bad-time"])
def test_timestamp_rejects_invalid_or_naive_values(value):
    with pytest.raises(ValueError):
        rules.parse_timestamp(value)


def test_timestamp_normalizes_offset_and_truncates_instead_of_rounding():
    value = datetime(2026, 9, 29, 20, 1, 2, 999999, tzinfo=timezone(timedelta(hours=8)))
    assert rules.timestamp(value) == "2026-09-29T12:01:02Z"
    assert rules.parse_timestamp(value.isoformat()) == value.astimezone(timezone.utc)


def release_document():
    return {
        "schema_version": 1,
        "records": {
            "10": {
                "original_release_date": "2026-09-28T20:00:00.123+08:00",
                "observed_at": AT,
                "source_field": "originalReleaseDate",
                "source_name": "Declared export",
                "source_url": "https://example.org/dates",
                "headers": {"token": "discard"},
            }
        },
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/dates",
        "https://u@example.org/dates",
        "https://u:p@example.org/dates",
        "https://example.org/dates?token=x",
        "https://example.org/dates#token",
        "https:///dates",
    ],
)
def test_release_provenance_rejects_private_or_non_https_locations(url):
    document = release_document()
    document["records"]["10"]["source_url"] = url
    with pytest.raises(ValueError, match="Source URL"):
        rules.validate_release_dates(document)


def test_release_storage_sanitizes_declared_fields_without_mutating_source(tmp_path):
    document = release_document()
    before = deepcopy(document)
    path = tmp_path / "dates.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    result = release_storage.load_release_dates(path)
    assert document == before
    assert set(result["10"]) == {
        "original_release_date",
        "observed_at",
        "source_field",
        "source_name",
        "source_url",
    }
    assert result["10"]["original_release_date"] == "2026-09-28T12:00:00Z"
    assert newness.load_release_dates(path) == result
    assert (
        newness.RELEASE_DATES_PATH
        == Path(__file__).resolve().parents[1] / "data/twitch_release_dates.json"
    )


def test_attachment_retains_captured_igdb_decision_and_compares_at_badge_time():
    # Capture at the 30-day boundary with valid metadata, then reuse that decision.
    prediction = rules.evaluate_date(
        "2026-08-30T12:00:00Z",
        "2026-09-29T11:59:59Z",
        NOW - timedelta(seconds=1),
        source=rules.SOURCES[1],
    )
    original_prediction = deepcopy(prediction)
    accepted = [
        {
            "game_id": "10",
            "game_name": "Boundary",
            "verification": {"status": "new", "observed_at": "2026-09-29T11:59:59Z"},
        }
    ]
    verification = deepcopy(accepted[0]["verification"])
    report = rules.attach_experiments(
        accepted, [], {}, {}, NOW, igdb_predictions={"10": prediction}
    )
    assert accepted[0]["release_experiment"][rules.SOURCES[1]] == original_prediction
    assert accepted[0]["release_experiment"][rules.SOURCES[1]] is not prediction
    assert accepted[0]["verification"] == verification
    assert prediction == original_prediction
    assert report["reference_checks"][0]["agrees_with_reference"] is True
    assert report["confirms_twitch_new_badge"] is False


@pytest.mark.parametrize(
    "module_name", ["collectors.twitch_newness", "radar_backend.adapters.twitch_newness"]
)
def test_newness_facades_resolve_current_callbacks(monkeypatch, module_name):
    import importlib

    facade = importlib.import_module(module_name)
    monkeypatch.setattr(facade, "timestamp", lambda value: "patched-stamp")
    result = facade.evaluate_date(None, None, NOW, source=rules.SOURCES[0])
    assert result["evaluated_at"] == "patched-stamp"


@pytest.mark.parametrize(
    "module_name", ["scripts.load_twitch_tracking", "radar_backend.adapters.frontend_inputs"]
)
def test_input_facades_read_the_one_database_loader(monkeypatch, module_name):
    import importlib
    from radar_backend.adapters import database_inputs

    facade = importlib.import_module(module_name)
    monkeypatch.setattr(database_inputs, "load_inputs", lambda: {"bundle": "one snapshot"})
    monkeypatch.setattr(database_inputs, "load_tracking", lambda: {"registry": "alone"})
    assert facade.load_published_inputs() == {"bundle": "one snapshot"}
    assert facade.load_published_tracking() == {"registry": "alone"}
    # Nothing in either facade can read a Git revision or a raw GitHub URL any more.
    assert not {"frontend_head", "read_published_json", "urlopen", "subprocess"} & set(vars(facade))
