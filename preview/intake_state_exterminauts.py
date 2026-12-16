"""Reads the Steam backend's Twitch intake state from the database (nothing written).

One-off check (2026-12-16, the owner chose it): is Exterminauts (Steam 4039200)
still rechecked once a day after Twitch stopped tracking it on 12/14?
"""
import json
from datetime import datetime, timezone

from radar_core.storage import primary

SOURCE = "danielet087/game-trend-radar-backend@main"
STATE = "data/twitch_steam_import_state.json"
APPID = 4039200
printed = 0

head, files = primary.read_files(SOURCE, [STATE])
print("NOW", datetime.now(timezone.utc).isoformat(timespec="seconds"))
print("HEAD", json.dumps({key: head.get(key) for key in ("generation", "manifest_digest")}), flush=True)
state = json.loads(files[STATE].decode("utf-8"))
print("TOP", json.dumps({key: value if not isinstance(value, (dict, list)) else f"<{type(value).__name__} {len(value)}>"
                          for key, value in state.items()}, ensure_ascii=False)[:1500])


def show(label, path, node):
    global printed
    if printed < 6:
        printed += 1
        print(label, path, json.dumps(node, ensure_ascii=False)[:3000], flush=True)


def walk(node, path):
    if isinstance(node, dict):
        if str(APPID) in node:
            show("ENTRY_BY_KEY", f"{path}.{APPID}", node[str(APPID)])
        if node.get("appid") in (APPID, str(APPID)) or node.get("steam_appid") in (APPID, str(APPID)):
            show("ENTRY_BY_FIELD", path, node)
        for key, value in node.items():
            walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            walk(value, f"{path}[{index}]")


walk(state, "$")
print("MATCHES", printed)
