"""Read-only: the Steam reference rows and store facts the trial's listings would give (2026-12-09)."""
import json
import sys
from pathlib import Path

data = Path(sys.argv[1])
report = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 and Path(sys.argv[2]).is_file() else {}
references = json.loads((data / "steam_references.json").read_text())
facts = json.loads((data / "store_facts.json").read_text()) if (data / "store_facts.json").is_file() else {}


def show(kind, **fields):
    print("PAGES", json.dumps({"kind": kind, **fields}, ensure_ascii=False), flush=True)


show("report", **{key: report.get(key) for key in ("listing_state", "listed_appids", "listed_reference_appids")})
for row in references.get("games") or []:
    listing = (row.get("reference") or {}).get("listing")
    if listing is None:
        continue
    reference = {key: value for key, value in row["reference"].items() if key != "listing"}
    show("reference", appid=row.get("appid"), name=row.get("name"), release_start=row.get("release_start"),
         release_precision=row.get("release_precision"), reference=reference,
         listing={key: value for key, value in listing.items() if key != "twitch_admission"},
         proof_twitch=(listing.get("twitch_admission") or {}).get("twitch_game_id"),
         demo=((facts.get("games") or {}).get(str(row.get("appid"))) or {}).get("demo"))
