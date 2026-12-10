"""Read-only (2026-12-10): the Japan eShop lookup counts of earlier console receipts.

Reads nintendo_refresh_status.json at the snapshots the 12-07, 12-08 and 12-09
08:30 runs and the 12-09 14:39 manual run published, to compare request use
and budget stops before and after igdb-backend#54. Nothing is written.
"""
import json

from radar_core.storage import primary

SOURCE = "danielet087/game-trend-radar@main"
STATUS = "data/nintendo_refresh_status.json"
SNAPSHOTS = {
    "12-07 08:30": "49b223259b326c62f39fa972c11524a955a10482fa8c162df5e617e9ef801da7",
    "12-08 08:30": "5d66675c42e3b5b2ed271db22cd6503deefcf9c28357431debb1fbda3c8e78f4",
    "12-09 08:30": "239213269daa51081e54eb47ed21fbee55aa59e7f8ded8edf0fba87dacc8ef2d",
    "12-09 14:39": "82fc9a098250a3bcf15024e86d56d05d16c328a9ecb64e9a7b8698193a970bb5",
    "12-10 08:30": "ce2c32951bdc98f08e5a8a6efb97ae1e6dfcebb5242c8a71049fe97f5cbee155",
}
for label, digest in SNAPSHOTS.items():
    try:
        _, files = primary.read_files(SOURCE, [STATUS], revision=digest)
        status = json.loads(files[STATUS].decode("utf-8"))
        print("HIST", label, json.dumps({"generated_at": status.get("generated_at"), "nintendo_japan": status.get("nintendo_japan"),
                                         "release_times": status.get("release_times")}, ensure_ascii=False), flush=True)
    except Exception as error:  # A snapshot that is gone says so.
        print("HIST", label, "unreadable", repr(error)[:300], flush=True)
