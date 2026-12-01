"""One-off, 2026-12-01: drop the six categories the owner does not watch from
data that was already collected (the owner: 「如果已經有收集數據就刪掉他們六個的」).
Delete this script, its test and its workflow once the data is clean.

* scan: list every remaining mention of the six in the Twitch-related database
  sources. Read only.
* site: remove the six from every hour of the raw day files, closing views and
  compact views in the database-only Twitch views source, and delete their own
  series files (left from September and October), written back with a
  compare-and-swap on the generation that was read.
* releases: remove the six from the archived raw days (twitch-history-YYYY-MM).
  A rewritten day goes up under a temporary name and is checked before it
  replaces the old asset; then the month's manifest records the new digests.

Only the six's entries change. A file whose JSON layout cannot be reproduced
byte for byte, or that would still name one of the six, is refused, and an
apply run with any refusal writes nothing. Without --apply nothing is written.
"""
from __future__ import annotations

if __package__ in {None, ""}:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
from collections import Counter
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from radar_backend.domain.twitch_candidates import NOT_COLLECTED_IDS
from scripts.archive_twitch_history import MANIFEST, _manifest, compress, sha256

SIX = frozenset(NOT_COLLECTED_IDS)
LAYOUTS = {
    "compact": {"ensure_ascii": False, "separators": (",", ":")},  # raw day files
    "sorted": {"ensure_ascii": False, "separators": (",", ":"), "sort_keys": True},  # views
    "pretty": {"ensure_ascii": False, "indent": 2},  # raw day files archived before the compact layout
}
TAG = re.compile(r"twitch-history-\d{4}-\d{2}")
SCAN_SOURCES = (
    ("danielet087/game-trend-radar", "main"),
    ("danielet087/game-trend-radar", "twitch-views"),
    ("danielet087/game-trend-radar-twitch-backend", "main"),
    ("danielet087/game-trend-radar-igdb-backend", "main"),
)


def dump(value, layout: str) -> bytes:
    return (json.dumps(value, **LAYOUTS[layout]) + "\n").encode("utf-8")


def layout_of(raw: bytes, value) -> str:
    for name in LAYOUTS:
        if dump(value, name) == raw:
            return name
    raise ValueError("its JSON layout cannot be reproduced byte for byte")


def mentions(value, path: str = "") -> Counter:
    """Where a key or a string equals one of the six IDs; dates and hours read as *."""
    found = Counter()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in SIX:
                found[f"{path}/<id>"] += 1
            found += mentions(item, f"{path}/{'*' if key[:1].isdigit() else key}")
    elif isinstance(value, list):
        for item in value:
            found += mentions(item, path + "[]")
    elif isinstance(value, str) and value in SIX:
        found[path] += 1
    return found


def _named_by(item) -> str | None:
    """The ID a list item stands for: a bare ID, or an entry's game_id."""
    key = item if isinstance(item, str) else item.get("game_id") if isinstance(item, dict) else None
    return str(key) if key is not None and str(key) in SIX else None


def prune(value) -> int:
    """Drop every other list item and key naming one of the six (the Chinese
    discovery's ID lists and audit entries); how many went."""
    gone = 0
    if isinstance(value, dict):
        for key in [key for key in value if key in SIX]:
            del value[key]
            gone += 1
        for item in value.values():
            gone += prune(item)
    elif isinstance(value, list):
        kept = [item for item in value if _named_by(item) is None]
        gone += len(value) - len(kept)
        value[:] = kept
        for item in kept:
            gone += prune(item)
    return gone


def strip(raw: bytes) -> tuple[bytes | None, Counter]:
    """The file without the six (None when nothing changes): their hourly
    entries counted per ID, every other mention under "other"."""
    value = json.loads(raw)
    layout = layout_of(raw, value)
    removed = Counter()
    hours = value.get("hours") if isinstance(value, dict) else None
    for entry in hours.values() if isinstance(hours, dict) else ():
        games = entry.get("games") if isinstance(entry, dict) else None
        if isinstance(games, list):
            removed.update(key for key in map(_named_by, games) if key)
    other = prune(value) - sum(removed.values())
    if other:
        removed["other"] = other
    left = mentions(value)
    if left:
        raise ValueError("still names the six at " + ", ".join(sorted(left)))
    return (dump(value, layout) if removed else None), removed


def _named(counter: Counter) -> dict:
    return {("其他提到的地方" if key == "other" else f"{NOT_COLLECTED_IDS[key]} ({key})"): count
            for key, count in sorted(counter.items())}


def drop_site(*, apply: bool, revision: str | None) -> dict:
    """Plan (and with apply, write) the views source without the six."""
    from radar_core.storage.sql import StorageError
    from radar_backend.state import twitch_views_store as views
    from radar_backend.state.twitch_history_views import CLOSE_PATH, COMPACT_PATH, HISTORY_PATH
    from radar_backend.state.twitch_series import SERIES_PATH

    for attempt in range(1, views.CAS_ATTEMPTS + 1):
        head, files = views.read((HISTORY_PATH, CLOSE_PATH, COMPACT_PATH))
        # Their own series files go whole; the index never listed them.
        deleted = sorted(path for path in head["manifest"] if views.is_view(path)
                         and any(path.startswith(f"{SERIES_PATH}{key}/") for key in SIX))
        changed, removed, refused = {}, Counter(), {}
        before = after = 0
        for path, raw in sorted(files.items()):
            try:
                new, gone = strip(raw)
            except ValueError as error:
                refused[path] = str(error)
                continue
            if new is not None:
                changed[path] = new
                removed += gone
                before, after = before + len(raw), after + len(new)
        report = {"generation": head["generation"], "files": len(files), "changed": sorted(changed), "deleted": deleted,
                  "removed": _named(removed), "bytes_before": before, "bytes_after": after, "refused": refused}
        if not apply or refused or not (changed or deleted):
            return report
        try:
            receipt = views._write(changed, deleted, base_generation=head["generation"], payload_revision=revision)
        except StorageError as error:
            if error.code == "STALE_GENERATION" and attempt < views.CAS_ATTEMPTS:
                continue  # Plan again from the newer generation.
            raise
        head, back = views.read(tuple(changed))
        if any(back.get(path) != raw for path, raw in changed.items()) or any(path in head["manifest"] for path in deleted):
            raise RuntimeError("The views source does not hold what was written")
        return {**report, "written": True, "generation": receipt.get("generation")}
    raise StorageError("STALE_GENERATION", "The views source kept changing during the removal.")


class Assets:
    """Release assets through the gh CLI; the tests substitute an in-memory store."""

    def __init__(self, repository: str):
        self.repository = repository

    def _gh(self, *args: str) -> str:
        result = subprocess.run(["gh", *args], check=False, capture_output=True, text=True, timeout=300)
        if result.returncode:
            raise RuntimeError(f"gh {' '.join(args[:2])} failed: {result.stderr.strip()[:300]}")
        return result.stdout

    def tags(self) -> list[str]:
        out = self._gh("release", "list", "--repo", self.repository, "--limit", "200",
                       "--json", "tagName", "--jq", ".[].tagName")
        return sorted(tag for tag in out.split() if TAG.fullmatch(tag))

    def ids(self, tag: str) -> dict[str, int]:
        out = self._gh("api", f"repos/{self.repository}/releases/tags/{tag}",
                       "--jq", '.assets[] | "\\(.name)\\t\\(.id)"')
        return {name: int(number) for name, number in (line.split("\t") for line in out.splitlines() if line)}

    def download(self, tag: str, name: str, directory: Path) -> bytes:
        directory.mkdir(parents=True, exist_ok=True)
        self._gh("release", "download", tag, "--repo", self.repository, "--pattern", name,
                 "--dir", str(directory), "--clobber")
        return (directory / name).read_bytes()

    def upload(self, tag: str, path: Path) -> None:
        self._gh("release", "upload", tag, str(path), "--repo", self.repository)

    def delete(self, asset_id: int) -> None:
        self._gh("api", "-X", "DELETE", f"repos/{self.repository}/releases/assets/{asset_id}")

    def rename(self, asset_id: int, name: str) -> None:
        self._gh("api", "-X", "PATCH", f"repos/{self.repository}/releases/assets/{asset_id}", "-f", f"name={name}")


def replace(assets, tag: str, name: str, raw: bytes, work: Path) -> None:
    """Swap an asset for raw without ever leaving the name without a checked copy."""
    temporary = name.replace(".json", ".next.json", 1)
    held = assets.ids(tag)
    if name not in held:
        raise RuntimeError(f"{tag}/{name} is missing")
    if temporary in held:
        assets.delete(held[temporary])  # An unfinished earlier attempt.
    path = work / temporary
    path.write_bytes(raw)
    assets.upload(tag, path)
    if sha256(assets.download(tag, temporary, work / "check")) != sha256(raw):
        raise RuntimeError(f"{tag}/{temporary} did not verify after upload")
    held = assets.ids(tag)
    assets.delete(held[name])
    assets.rename(held[temporary], name)
    if sha256(assets.download(tag, name, work / "check")) != sha256(raw):
        raise RuntimeError(f"{tag}/{name} did not verify after the swap")


def drop_releases(assets, *, apply: bool, work: Path) -> dict:
    """Plan every month first; with apply and no refusal, rewrite the changed days."""
    plans, months, removed, refused = {}, {}, Counter(), {}
    for tag in assets.tags():
        directory = work / tag
        manifest = _manifest(assets.download(tag, MANIFEST, directory), tag)
        month = {"days": 0, "changed": [], "gzip_before": 0, "gzip_after": 0}
        for day, held in sorted(manifest["days"].items()):
            month["days"] += 1
            packed = assets.download(tag, held["asset"], directory)
            raw = gzip.decompress(packed)
            if sha256(packed) != held["gzip_sha256"] or sha256(raw) != held["json_sha256"]:
                refused[day] = "the archived copy does not match its manifest"
                continue
            try:
                new, gone = strip(raw)
            except ValueError as error:
                refused[day] = str(error)
                continue
            (directory / held["asset"]).unlink()
            if new is None:
                continue
            fresh = compress(new)
            plans.setdefault(tag, (manifest, {}))[1][day] = (held["asset"], new, fresh)
            removed += gone
            month["changed"].append(day)
            month["gzip_before"] += len(packed)
            month["gzip_after"] += len(fresh)
        months[tag] = month
    report = {"months": months, "removed": _named(removed), "refused": refused}
    if not apply or refused:
        return report
    for tag, (manifest, days) in plans.items():
        directory = work / tag
        for day, (asset, new, fresh) in days.items():
            replace(assets, tag, asset, fresh, directory)
            manifest["days"][day] = {"json_sha256": sha256(new), "json_bytes": len(new),
                                     "gzip_sha256": sha256(fresh), "gzip_bytes": len(fresh), "asset": asset}
        manifest["days"] = dict(sorted(manifest["days"].items()))
        text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        replace(assets, tag, MANIFEST, text.encode("utf-8"), directory)
    return {**report, "written": True}


def _documents(path: str, raw: bytes):
    if path.endswith((".jsonl", ".ndjson")):
        return [json.loads(line) for line in raw.splitlines() if line.strip()]
    return [json.loads(raw)]


def scan(sources=SCAN_SOURCES) -> dict:
    """Every file in the Twitch-related sources that still names one of the six."""
    from radar_core.storage import primary
    from radar_core.storage.sql import StorageError

    report = {}
    for repository, branch in sources:
        try:
            _, files = primary.read_files(repository, None, branch=branch)
        except StorageError as error:
            report[f"{repository}@{branch}"] = {"error": error.code}
            continue
        hits = {}
        for path, raw in sorted(files.items()):
            try:
                places = sum((mentions(value) for value in _documents(path, raw)), Counter())
            except ValueError:
                places = Counter({"<unparsed>": sum(raw.count(f'"{key}"'.encode()) for key in SIX)})
            if sum(places.values()):
                hits[path] = dict(places)
        report[f"{repository}@{branch}"] = {"files": len(files), "mentions": hits}
    return report


def _revision() -> str:
    from radar_core.publication import snapshot_revision
    return snapshot_revision({"schema": 1, "code": os.environ["GITHUB_SHA"], "run": os.environ["GITHUB_RUN_ID"],
                              "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"), "job": "drop-not-collected"})


def _summary(target: str, report: dict, apply: bool) -> str:
    if target == "scan":
        lines = []
        for source, value in report.items():
            hits = value.get("mentions", {})
            groups = Counter(path.rsplit("/", 1)[0] + "/" for path in hits)
            lines.append(f"- {source}：{value.get('error') or f'{len(hits)} 個檔案提到這六個'}"
                         + "".join(f"\n  - {group}：{count} 個" for group, count in sorted(groups.items())))
        return "\n".join(lines)
    verb = "已刪除" if report.get("written") else "會刪除" if apply else "試跑：會刪除"
    removed = "、".join(f"{name} {count} 筆" for name, count in report["removed"].items()) or "沒有"
    if target == "site":
        text = (f"{verb} {len(report['changed'])} 個檔案裡的資料（{removed}），"
                f"{report['bytes_before'] / 1e6:.1f} MB → {report['bytes_after'] / 1e6:.1f} MB；"
                f"整個刪掉 {len(report['deleted'])} 個它們自己的系列檔。")
    else:
        days = sum(len(month["changed"]) for month in report["months"].values())
        before = sum(month["gzip_before"] for month in report["months"].values())
        after = sum(month["gzip_after"] for month in report["months"].values())
        text = f"{verb}封存的 {days} 天裡的資料（{removed}），壓縮檔 {before / 1e6:.1f} MB → {after / 1e6:.1f} MB。"
    if report["refused"]:
        text += f" 拒絕 {len(report['refused'])} 個：" + "；".join(f"{key}：{why}" for key, why in report["refused"].items())
    return text


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("scan", "site", "releases"), required=True)
    parser.add_argument("--apply", action="store_true", help="Write the change; otherwise only report.")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    args = parser.parse_args(argv)
    if args.target == "scan":
        report = scan()
    elif args.target == "site":
        report = drop_site(apply=args.apply, revision=_revision() if args.apply else None)
    else:
        if not args.repository:
            raise SystemExit("A GitHub repository for the releases is required")
        with tempfile.TemporaryDirectory(prefix="twitch-drop-six.") as temporary:
            report = drop_releases(Assets(args.repository), apply=args.apply, work=Path(temporary))
    summary = _summary(args.target, report, args.apply)
    print(summary)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(f"### 刪掉不看的六個分類（{args.target}）\n\n{summary}\n")
    return 1 if report.get("refused") else 0


if __name__ == "__main__":
    raise SystemExit(main())
