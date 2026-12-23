"""Pure follower freshness, eligibility and ordering rules."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from statistics import median

RULE = "followers_gt_1000_viewers_gte_10_v1"
MAX_AGE = timedelta(hours=24)
MIN_FOLLOWERS = 1000
MIN_VIEWERS = 10
# Qualified channels with at most this many followers have a total of their
# own, kept since 2026-12 (see summarize_metrics): the whole total is mostly
# the largest channels' and does not tell how a game does for smaller ones.
MID_SIZE_FOLLOWERS = 10_000
CHINESE_DISCOVERY_MIN_VIEWERS = 100
CHINESE_LANGUAGE_SOURCE = "helix_language_filter"
# The 60-viewer tier was added on 2026-11-26 (the stream planning default);
# hours saved before then keep the three older tiers.
VIEWER_TIERS = (30, 50, 60, 100)
LEGACY_VIEWER_TIERS = (30, 50, 100)
# Four more totals of every census, kept since 2026-12 (see audience_detail).
# The two small tiers sit beside VIEWER_TIERS, not inside: the pages tell the
# stored tier lists apart by their length.
SMALL_VIEWER_TIERS = (10, 20)
NEW_STREAM = timedelta(hours=1)
# A channel counts as a VTuber's when one of its stream tags contains one of
# these, case ignored. Tags are the streamer's own words: only the totals are
# kept, never a tag.
VTUBER_TAG_PARTS = ("vtuber", "vstreamer", "버튜버", "ブイチューバー", "バーチャル", "虛擬", "虚拟")


def streamer_counts_above_viewers(viewer_counts):
    """Count channels strictly above each viewer tier in the census."""
    return [sum(viewers > threshold for viewers in viewer_counts) for threshold in VIEWER_TIERS]


def tier_layout(counts):
    """The tiers a list of counts was collected with, or None."""
    if not isinstance(counts, list):
        return None
    return next((tiers for tiers in (VIEWER_TIERS, LEGACY_VIEWER_TIERS) if len(tiers) == len(counts)), None)


def _counts_fit(tiers, counts, *, viewers, streamers):
    """Counts of channels above rising tiers that one census can hold."""
    if (not all(type(count) is int and 0 <= count <= streamers for count in counts)
            or counts != sorted(counts, reverse=True)):
        return False
    minimum_viewers = sum((threshold - previous) * count
                          for threshold, previous, count in zip(tiers, (-1, *tiers), counts))
    return minimum_viewers <= viewers


def valid_viewer_tiers(counts, *, viewers, streamers):
    tiers = tier_layout(counts)
    return tiers is not None and _counts_fit(tiers, counts, viewers=viewers, streamers=streamers)


def _started(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _vtuber(stream):
    tags = stream.get("tags")
    return isinstance(tags, list) and any(
        isinstance(tag, str) and any(part in tag.casefold() for part in VTUBER_TAG_PARTS) for tag in tags)


def audience_detail(streams, *, measured_at, median_fn=median, languages=True):
    """Four more totals of one census, which cannot be rebuilt later:

    above      channels above each of SMALL_VIEWER_TIERS
    new        channels that went live less than an hour before measured_at:
               how many, their viewers, their median viewers
    vtuber     channels with a VTuber tag: how many, their viewers
    languages  broadcast language -> [channels, viewers] (worldwide only)

    Totals only: nothing here names a channel, a title or a tag. None when
    the census found no channel, so a stored block always describes a
    channel or more.
    """
    streams = list(streams)
    if not streams:
        return None
    finished = _started(measured_at)
    counts = [stream["viewer_count"] for stream in streams]
    fresh = [stream["viewer_count"] for stream in streams
             if finished and (began := _started(stream.get("started_at"))) and finished - began < NEW_STREAM]
    virtual = [stream["viewer_count"] for stream in streams if _vtuber(stream)]
    detail = {
        "above": [sum(viewers > tier for viewers in counts) for tier in SMALL_VIEWER_TIERS],
        "new": [len(fresh), sum(fresh), median_fn(fresh) if fresh else None],
        "vtuber": [len(virtual), sum(virtual)],
    }
    if languages:
        totals = {}
        for stream in streams:
            entry = totals.setdefault(str(stream.get("language") or "other"), [0, 0])
            entry[0] += 1
            entry[1] += stream["viewer_count"]
        detail["languages"] = dict(sorted(totals.items(), key=lambda item: (-item[1][1], item[0])))
    return detail


def valid_audience_detail(detail, *, viewers, streamers, tiers=None, languages=True):
    """Whether the block fits the census beside it. ``tiers`` is that census's
    streamer_counts_above_viewers, when it has one."""
    def whole(value):
        return type(value) is int and value >= 0

    def part(values, size):
        """[channels, their viewers, ...]: no channel and no viewer, or some of the census."""
        return (isinstance(values, list) and len(values) == size and whole(values[0]) and whole(values[1])
                and values[0] <= streamers and values[1] <= viewers and (values[0] > 0 or values[1] == 0))

    if (not isinstance(detail, dict) or streamers < 1
            or set(detail) != {"above", "new", "vtuber", *(("languages",) if languages else ())}):
        return False
    above, fresh, virtual = detail["above"], detail["new"], detail["vtuber"]
    larger = tier_layout(tiers) or ()
    if (not isinstance(above, list) or len(above) != len(SMALL_VIEWER_TIERS)
            or not _counts_fit((*SMALL_VIEWER_TIERS, *larger), [*above, *(tiers if larger else ())],
                               viewers=viewers, streamers=streamers)):
        return False
    if not part(fresh, 3) or not part(virtual, 2):
        return False
    middle = fresh[2]
    if fresh[0] == 0 and middle is not None or fresh[0] > 0 and not (
            type(middle) in (int, float) and math.isfinite(middle) and 0 <= middle <= fresh[1]):
        return False
    if languages:
        totals = detail["languages"]
        if (not isinstance(totals, dict)
                or not all(isinstance(code, str) and 0 < len(code) <= 16 and isinstance(pair, list)
                           and len(pair) == 2 and whole(pair[0]) and whole(pair[1]) and pair[0] > 0
                           for code, pair in totals.items())
                or sum(pair[0] for pair in totals.values()) != streamers
                or sum(pair[1] for pair in totals.values()) != viewers):
            return False
    return True


def chinese_language(value):
    code = str(value or "").strip().lower().replace("_", "-")
    return code if code.split("-", 1)[0] == "zh" else None


def chinese_channels(channels):
    """Use the broadcast language declared to Twitch, never names or location."""
    return [row for row in channels if chinese_language(row.get("language"))]


def chinese_metrics(viewer_counts, *, median_fn=median):
    return {
        "viewer_count": sum(viewer_counts),
        "streamer_count": len(viewer_counts),
        "median_viewer_count": median_fn(viewer_counts) if viewer_counts else None,
        "largest_stream_viewer_count": max(viewer_counts, default=0),
        "streamer_counts_above_viewers": streamer_counts_above_viewers(viewer_counts),
    }


def with_detail(metrics, streams, *, measured_at, median_fn=median, languages=True):
    """The census totals plus the audience_detail block, when a time is given and a channel was live."""
    detail = audience_detail(streams, measured_at=measured_at, median_fn=median_fn,
                             languages=languages) if measured_at else None
    return {**metrics, "audience_detail": detail} if detail else metrics


def _fresh_record(
    row: object, now: datetime, *, parse_timestamp, timestamp, max_age
) -> dict | None:
    if not isinstance(row, dict) or type(row.get("total")) is not int or row["total"] < 0:
        return None
    try:
        observed = parse_timestamp(row.get("observed_at"))
    except (ValueError, TypeError):
        return None
    if not observed <= now < observed + max_age:
        return None
    return {"total": row["total"], "observed_at": timestamp(observed)}


def priority(row):
    experiments = row.get("release_experiment", {})
    signal = any(
        (
            isinstance(trial, dict) and trial.get("predicted_new") is True
            for trial in experiments.values()
        )
    )
    rank = 0 if row.get("verification", {}).get("status") == "new" else 1 if signal else 2
    return (rank, -row["viewer_count"], row["game_id"])


def summarize_metrics(
    eligible, low_viewers, low_followers, unknown, *, rule, min_followers, min_viewers, median_fn
):
    """The totals of one census; ``eligible`` holds each qualified channel's (viewers, followers).

    up_to_10000_followers: of those channels, the ones up to MID_SIZE_FOLLOWERS,
    [channels, their viewers]. Left out when no channel qualified, so qualified
    channels without the pair mean an hour from before it was kept.
    """
    counts = [viewers for viewers, _ in eligible]
    mid_size = [viewers for viewers, followers in eligible if followers <= MID_SIZE_FOLLOWERS]
    return {
        "rule": rule,
        "min_followers_exclusive": min_followers,
        "min_viewers_inclusive": min_viewers,
        "followers_max_age_hours": 24,
        "status": "partial" if unknown else "complete",
        "median_viewer_count": median_fn(counts) if counts and not unknown else None,
        "eligible_streamer_count": len(counts),
        "eligible_viewer_count": sum(counts),
        **({"up_to_10000_followers": [len(mid_size), sum(mid_size)]} if counts else {}),
        "excluded_low_viewer_count": low_viewers,
        "excluded_low_follower_count": low_followers,
        "unknown_follower_count": unknown,
    }

