"""The database-only home of the high-churn Twitch views.

Raw day files, closing views and per-game series live in the storage source
``danielet087/game-trend-radar@twitch-views`` (since 2026-11-18), not in the
frontend source; the site deploy adds the files back. Every writer materializes
them from that source, changes them locally and writes them back with a
compare-and-swap on the generation it read: a failure stops the publication and
nothing is overwritten.

``data/publication/twitch_views.json`` in the frontend source records that move.
Nothing here reads or writes it; the site deploy still may.

Only names, digests and byte counts are logged; never credentials.
"""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Iterable

from radar_core.publication import snapshot_revision
from radar_core.storage import primary
from radar_core.storage.sql import StorageError

from radar_backend.state.twitch_history_views import CLOSE_PATH, HISTORY_PATH
from radar_backend.state.twitch_series import SERIES_PATH

REPOSITORY = "danielet087/game-trend-radar"
BRANCH = "twitch-views"
FRONTEND_BRANCH = "main"
SOURCE = f"{REPOSITORY}@{BRANCH}"
# The compact view left on 2026-12-04 (state/twitch_history_views.py).
PREFIXES = (HISTORY_PATH, CLOSE_PATH, SERIES_PATH)
INDEX = SERIES_PATH + "index.json"
CAS_ATTEMPTS = 3


def is_view(path: str) -> bool:
    return path.endswith(".json") and path.startswith(PREFIXES)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def local_views(root: Path) -> dict[str, bytes]:
    files = {}
    for prefix in PREFIXES:
        base = root / prefix
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.json")):
            if path.is_symlink() or not path.is_file():
                raise ValueError("Twitch views cannot use symlinks")
            relative = path.relative_to(root).as_posix()
            if PurePosixPath(relative).as_posix() != relative:
                raise ValueError("Unsafe Twitch view path")
            files[relative] = path.read_bytes()
    return files


def _clear_local(root: Path) -> None:
    for path in local_views(root):
        (root / path).unlink()


def read(paths: Iterable[str]) -> tuple[dict, dict[str, bytes]]:
    """One consistent read of the views source; ``()`` returns only the head."""
    head, files = primary.read_files(REPOSITORY, paths=tuple(paths), branch=BRANCH)
    if any(not is_view(path) for path in files):
        raise StorageError("INVALID_PATH", "The views source holds a document outside its directories.")
    return head, files


def read_into(root: Path, paths: Iterable[str]) -> dict:
    """Write the selected views under root and return the head they came from."""
    head, files = read(paths)
    for path, raw in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return head


def materialize(root: Path) -> dict:
    """Replace the checkout's views with the authoritative database copy."""
    known = local_views(root)
    head, files = primary.read_files(REPOSITORY, paths=PREFIXES, branch=BRANCH, known_files=known)
    if any(not is_view(path) for path in files):
        raise StorageError("INVALID_PATH", "The views source holds a document outside its directories.")
    if INDEX not in files:
        # An empty source would let a merge start a new, tiny history.
        raise StorageError("MISSING_VIEWS", "The views source has no series index.")
    _clear_local(root)
    for path, raw in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return {"generation": head["generation"], "files": len(files)}


def _write(changed: dict[str, bytes], deleted: list[str], *, base_generation: int,
           payload_revision: str) -> dict:
    operation_id = snapshot_revision({
        "payload_revision": payload_revision, "deleted": deleted,
        "changed": {path: _digest(raw) for path, raw in sorted(changed.items())},
    })
    return primary.write_files(
        REPOSITORY, changed, base_generation=base_generation, deleted=deleted,
        operation_id=operation_id, payload_revision=payload_revision,
        branch=BRANCH, projection_required=False,
    )


def sync(root: Path, *, payload_revision: str, base_generation: int) -> dict:
    """Write every local difference to the database copy (compare-and-swap).

    The local views were materialized from ``base_generation``, so any newer
    generation stops the write instead of being overwritten.
    """
    local = local_views(root)
    head, _ = read(())
    if head["generation"] != base_generation:
        raise StorageError("STALE_GENERATION", "The views source changed after it was materialized.")
    manifest = {path: entry for path, entry in head["manifest"].items() if is_view(path)}
    changed = {path: raw for path, raw in local.items()
               if manifest.get(path, {}).get("digest") != _digest(raw)}
    deleted = sorted(path for path in manifest if path not in local)
    if not changed and not deleted:
        return {"status": "unchanged", "generation": head["generation"], "files": len(local)}
    receipt = _write(changed, deleted, base_generation=head["generation"], payload_revision=payload_revision)
    return {"status": "written", "generation": receipt.get("generation"), "changed": len(changed),
            "deleted": len(deleted), "files": len(local)}


def delete(paths: Iterable[str], *, base_generation: int, payload_revision: str) -> dict:
    """Remove views from the database copy if it is still at base_generation."""
    deleted = sorted(set(paths))
    if not deleted or any(not is_view(path) for path in deleted):
        raise ValueError("Only Twitch views can be deleted from the views source")
    receipt = _write({}, deleted, base_generation=base_generation, payload_revision=payload_revision)
    return {"status": "written", "generation": receipt.get("generation"), "deleted": len(deleted)}


def remove_local(root: Path) -> int:
    """After the write, keep the views out of the frontend commit."""
    count = len(local_views(root))
    _clear_local(root)
    for prefix in PREFIXES:
        base = root / prefix
        if not base.is_dir():
            continue
        for directory in [*sorted((p for p in base.rglob("*") if p.is_dir()), reverse=True), base]:
            if not any(directory.iterdir()):
                directory.rmdir()
    return count
