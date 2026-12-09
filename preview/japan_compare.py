"""Print the lists for the PR: what the branch's Japan eShop lookups change on the
site. Usage: japan_compare.py before_shown.json after_shown.json lookups.json"""
import json
import sys
from pathlib import Path

before, after, report = (json.loads(Path(path).read_text(encoding="utf-8")) for path in sys.argv[1:4])


def emit(tag, value):
    print(f"PREVIEW {tag} " + json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def shown(row):
    return f'{row["date"]} {row["time"] or "00:00"} {row["label"]}' if row else None


def same(a, b):
    return bool(a and b) and (a["title"], a["date"], a["nsuid"]) == (b["title"], b["date"], b["nsuid"])


counts = {"games": report["games"], "requests": report["requests"], "stopped": report["stopped"],
          "taiwan": report["taiwan"], "taiwan_codes": report["taiwan_codes"], "missing": 0, "new": 0,
          "new_by_code": 0, "new_by_name": 0, "still_missing": 0, "changed": 0, "kept": 0}
for row in report["versions"]:
    key = f'{int(str(row["id"]).replace("igdb:", ""))}|{row["platform"]}'
    was, now = before.get(key), after.get(key)
    base = {"id": row["id"], "name": row["name"], "name_en": row["name_en"], "platform": row["platform"],
            "release": row["release"], "was": shown(was), "now": shown(now), "title_now": (now or {}).get("title")}
    if not row["missing"]:
        counts["kept"] += 1
        # Found before: the branch must find the same product (or, by its names, what main finds today).
        if not (same(row["stored"], row["branch"]) or same(row["main"], row["branch"]) or row["branch"] is None and row["main"] is None):
            counts["changed"] += 1
            emit("CHANGED", {**base, "stored": row["stored"], "main": row["main"], "branch": row["branch"]})
        continue
    counts["missing"] += 1
    if row["branch"]:
        counts["new"] += 1
        counts["new_by_code" if row["by_code"] else "new_by_name"] += 1
        emit("NEW", {**base, "japan": row["branch"], "by_code": row["by_code"], "main_finds_it_too": same(row["main"], row["branch"]),
                     "codes": row["codes"], "checked_at": row["checked_at"]})
    else:
        counts["still_missing"] += 1
        if row["main"]:
            emit("LOST", {**base, "main": row["main"]})
        emit("STILL", {**base, "codes": row["codes"], "queries": row["queries"], "hardware_items": row["hardware_items"],
                       "near": row["near"], "checked_at": row["checked_at"], "status": row["branch_status"]})
moved = [key for key in sorted(set(before) | set(after)) if shown(before.get(key)) != shown(after.get(key))]
counts["display_changed"] = len(moved)
looked = {f'{int(str(row["id"]).replace("igdb:", ""))}|{row["platform"]}' for row in report["versions"] if row["branch"] and row["missing"]}
for key in moved:
    if key not in looked:
        emit("DISPLAY_OTHER", {"key": key, "was": shown(before.get(key)), "now": shown(after.get(key))})
emit("COUNTS", counts)
