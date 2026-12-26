"""The Twitch mapping executes the installed shared admission policy."""
from radar_core.domain import twitch_admission as core
from radar_backend.adapters import steam_twitch_mapping


def test_mapping_uses_shared_qualification_and_date_authority():
    assert steam_twitch_mapping.is_twitch_qualified is core.is_twitch_qualified
    assert steam_twitch_mapping.has_taiwan_store_date_authority is core.has_taiwan_store_date_authority
