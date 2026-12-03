"""Recheck the published receipt inside the workflow's shared concurrency lock.

The receipt is read from the database commit, which does not wait for the
hourly site deploy, so a queued run cannot collect the same hour twice.
"""
from __future__ import annotations

# Support both the historical module command and an absolute script path.
if __package__ in {None, ""}:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import datetime, timezone
import json
import os

from radar_backend.domain.time import hour_slot, parse_time, validate_slot

FRONTEND = "danielet087/game-trend-radar"


def published_slot(payload: dict | None, *, now: datetime) -> str | None:
    """The hour the published receipt measured; None before the first publication."""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValueError("Published JSON must be an object")
    if payload.get("schema_version") != 1 or payload.get("collection_complete") is not True:
        raise ValueError("Invalid publication receipt")
    start = parse_time(payload.get("collection_started_at"))
    completed = parse_time(payload.get("completed_at"))
    if payload.get("generated_at") != payload.get("completed_at"):
        raise ValueError("Receipt completion timestamps disagree")
    observed = validate_slot(payload.get("observed_slot", ""))
    target = parse_time(validate_slot(payload.get("target_slot", "")))
    if observed != hour_slot(start) or target > start:
        raise ValueError("Receipt slot does not match actual collection")
    if start > completed or completed > now:
        raise ValueError("Invalid or future publication timestamps")
    return observed


def decide(*, now: datetime, requested_slot: str = "", source: str = "manual",
           force: bool = False, receipt: dict | None = None) -> dict:
    if source not in {"cloudflare", "schedule", "manual"}:
        raise ValueError("Unknown trigger source")
    if force and source != "manual":
        raise ValueError("Only an explicit manual run can force collection")
    current = hour_slot(now)
    target = validate_slot(requested_slot) if requested_slot else current
    if source == "cloudflare" and not requested_slot:
        raise ValueError("Cloudflare dispatch requires target_slot")
    result = {"should_collect": False, "target_slot": target, "trigger_source": source}
    # An old queued request must not pretend to measure a missed historical hour.
    if target != current:
        return {**result, "reason": "stale_or_future_slot"}
    if published_slot(receipt, now=now) == current and not force:
        return {**result, "reason": "already_published"}
    return {**result, "should_collect": True, "reason": "manual_force" if force else "collection_due"}


def load_published() -> dict:
    from radar_core.storage import primary
    # A missing receipt or an unreadable database stops the run: neither is "no data yet".
    return primary.read_json(FRONTEND + "@main", "data/twitch_collection_status.json")


def main() -> None:
    event = os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch")
    source = "schedule" if event == "schedule" else os.environ.get("TRIGGER_SOURCE", "manual")
    decision = decide(now=datetime.now(timezone.utc), requested_slot=os.environ.get("TARGET_SLOT", ""),
                      source=source, force=os.environ.get("FORCE_COLLECTION", "false") == "true",
                      receipt=load_published())
    print(json.dumps(decision))
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            for key, value in decision.items():
                output.write(f"{key}={str(value).lower() if isinstance(value, bool) else value}\n")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(f"### 每小時收集檢查\n\n- 時段（UTC）：{decision['target_slot']}\n"
                          f"- 來源：{source}\n- 判定：{decision['reason']}\n\n")


if __name__ == "__main__":
    main()
