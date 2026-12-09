"""Print what the merge would change on the site: before.json (main) against
after.json (the branch), both from shown.mjs on the same rebuilt list, and the
NS/NS2 versions kept as before (lists.json)."""
import json
import sys
from pathlib import Path

before, after, lists = (json.loads(Path(path).read_text(encoding="utf-8")) for path in sys.argv[1:4])


def emit(tag, value):
    print(f"PREVIEW {tag} " + json.dumps(value, ensure_ascii=False, sort_keys=True))


def shown(row):
    return f'{row["date"]} {row["time"] or "（無時刻，倒數到 00:00）"} {row["label"]}'


japan, us, other, us_without_time, regions = [], [], [], [], {}
for key, now in sorted(after.items(), key=lambda item: (item[1]["date"], item[0])):
    was = before.get(key)
    if now["source"] == "IGDB" and now["platform"] in ("NS", "NS2", "PS5"):
        if now["region"] in ("worldwide", "north_america"):
            if not now["time"]:
                us_without_time.append(now)
        else:
            regions[now["region"]] = regions.get(now["region"], 0) + 1
    if was is not None and (was["date"], was["time"], was["label"]) == (now["date"], now["time"], now["label"]):
        continue
    item = {"id": now["id"], "name": now["name"], "platform": now["platform"], "released": now["released"],
            "was": shown(was) if was else None, "now": shown(now)}
    if now["title"].startswith("日本 eShop"):
        japan.append({**item, "official_date": now["official_date"], "japan_date": now["japan_date"]})
    elif now["title"].startswith("IGDB 只有美國日期"):
        us.append({**item, "igdb_region": now["region"]})
    else:
        other.append({**item, "title": now["title"]})
gone = [before[key] for key in sorted(before) if key not in after]
emit("COUNTS", {"versions_before": len(before), "versions_after": len(after), "ns_japan_changed": len(japan),
                "us_changed": len(us), "other_changed": len(other), "gone": len(gone),
                "gap_kept": len(lists["gap_kept"]), "no_japan_kept": len(lists["no_japan_kept"]),
                "us_without_time": len(us_without_time), "other_igdb_regions": regions,
                "listed": lists["listed"], "page_only": lists["page_only"], "retained": lists["retained"],
                "start": lists["start"], "checked_at": lists["checked_at"]})
emit("RECEIPT", lists["receipt"])
for tag, rows in (("NS_JAPAN_CHANGED", japan), ("NS_GAP_KEPT", lists["gap_kept"]),
                  ("NS_NO_JAPAN_KEPT", lists["no_japan_kept"]), ("US_CHANGED", us),
                  ("US_WITHOUT_TIME", us_without_time), ("OTHER_CHANGED", other), ("GONE", gone),
                  ("IGDB_WITH_JAPAN_PRODUCT", lists["igdb_with_japan_product"])):
    for row in rows:
        emit(tag, row)
