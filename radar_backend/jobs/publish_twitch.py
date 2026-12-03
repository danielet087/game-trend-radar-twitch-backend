"""Publication composition: a database workspace and an acknowledged job receipt."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import tempfile
from typing import Mapping

from radar_core.jobs import JobResult, JobStatus
from radar_core.publication import PublicationError
from radar_core.storage.sql import StorageError
from radar_backend.publication.twitch import freeze_snapshot, input_kind, publish_snapshot
from radar_backend.state.json_snapshot import write_json

FRONTEND = "danielet087/game-trend-radar"
# A busy database fails one attempt: another job held its lease past the
# 180-second wait (the daily backup holds it about ten minutes), the request's
# time budget ran out, or the views source kept changing. The same frozen
# snapshot is then published again from a fresh folder. Three attempts wait up
# to about nine minutes in all, inside the collection job's 40-minute limit.
BUSY = frozenset({"LEASE_BUSY", "TIME_BUDGET_EXCEEDED", "STALE_GENERATION"})
BUSY_ATTEMPTS = 3


def run_publication_job(
    snapshot: str | Path, environment: Mapping[str, str], *, receipt_output: str | Path | None = None,
) -> dict:
    from radar_core.storage.workspace import DatabaseWorkspace

    source = Path(snapshot).resolve()
    output = (Path(receipt_output) if receipt_output is not None else
              source.with_name("twitch_publication.json")).resolve()
    if output == source:
        raise ValueError("Publication receipt must not replace the collected snapshot")
    # A failed recovery attempt must not leave an older successful artifact
    # at the path the current workflow will upload.
    output.unlink(missing_ok=True)
    payload = freeze_snapshot(source)
    for attempt in range(1, BUSY_ATTEMPTS + 1):
        try:
            # A temporary folder holds the frontend source's newest database snapshot;
            # a newer write by another collector makes the commit retry from the latest one.
            with tempfile.TemporaryDirectory(
                prefix="radar-twitch-publish.", dir=environment.get("RUNNER_TEMP") or None,
            ) as temporary:
                repository = DatabaseWorkspace(temporary, FRONTEND, disposable_workspace=True)
                receipt = publish_snapshot(payload, repository)
            break
        except StorageError as error:
            if error.code not in BUSY or attempt == BUSY_ATTEMPTS:
                raise
            print(f"::warning::The database was busy ({error.code}); publishing the same snapshot again "
                  f"(attempt {attempt + 1} of {BUSY_ATTEMPTS}).")
    result = {
        **receipt.to_dict(),
        "input_kind": input_kind(payload),
        "job_result": JobResult(
            job="twitch_publication", status=JobStatus.COMPLETE,
            collection_complete=True, state_persisted=True, published=True,
            requires_publication=True,
            target_slot=payload.get("collection_schedule", {}).get("target_slot"),
            input_revision=receipt.input_revision,
        ).to_dict(),
    }
    # The committed revision is known only after the database accepts the
    # commit. The receipt stays outside the published files, so it cannot
    # create a circular revision.
    write_json(result, output)
    if receipt.attempts > 1:
        print(f"The database changed during publication; attempt {receipt.attempts} succeeded on the latest snapshot.")
    print(f"Published Twitch snapshot to the database at {receipt.published_revision}.")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish frozen Twitch latest, history and durable inputs")
    parser.add_argument("snapshot", nargs="?", default="output/twitch_live.json")
    parser.add_argument("--receipt-output")
    args = parser.parse_args()
    try:
        run_publication_job(args.snapshot, os.environ, receipt_output=args.receipt_output)
    except (ValueError, OSError, PublicationError, StorageError) as error:
        # A storage code (LEASE_BUSY, STALE_GENERATION, ...) is a constant, never a credential.
        kind = type(error).__name__ + (f" {error.code}" if isinstance(error, StorageError) else "")
        raise SystemExit(f"Twitch publication failed ({kind}); collected JSON remains unchanged.") from None


if __name__ == "__main__":
    main()
