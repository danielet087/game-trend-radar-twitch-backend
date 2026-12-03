"""Load the collection inputs from one database snapshot of the frontend source.

A missing document, a failed read or an invalid document is a collection
failure. It must never silently turn an established observation list into an
empty list.
"""

from __future__ import annotations

# Support both the historical module command and an absolute script path.
if __package__ in {None, ""}:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse

from radar_backend.adapters import database_inputs
from radar_backend.state.json_snapshot import write_json
from radar_backend.state.validation import (  # noqa: F401 - importable from the historical path
    validate_persisted_discovery,
    validate_persisted_mapping,
    validate_persisted_tracking,
)


def load_published_tracking() -> dict:
    return database_inputs.load_tracking()


def load_published_inputs() -> dict:
    return database_inputs.load_inputs()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load consistent Twitch tracking and Steam collection inputs from the database"
    )
    parser.add_argument("--output", default="output/twitch_tracking_input.json")
    parser.add_argument("--steam-output", default="output/steam_catalog_input.json")
    parser.add_argument("--mapping-output", default="output/twitch_steam_mapping_input.json")
    parser.add_argument("--discovery-output", default="output/twitch_steam_discovery_input.json")
    args = parser.parse_args()
    bundle = load_published_inputs()
    write_json(bundle["tracking_state"], args.output)
    write_json(bundle["steam_catalog"], args.steam_output)
    write_json(bundle["steam_mapping_state"], args.mapping_output)
    write_json(bundle["steam_discovery_state"], args.discovery_output)
    print(
        f"Loaded database snapshot {bundle['source_snapshot']}: "
        f"{len(bundle['tracking_state']['games'])} tracking entries, "
        f"{len(bundle['steam_catalog']['games'])} Steam games and "
        f"{len(bundle['steam_mapping_state']['games'])} mappings and "
        f"{len(bundle['steam_discovery_state']['games'])} Steam intake discoveries"
    )


if __name__ == "__main__":
    main()
