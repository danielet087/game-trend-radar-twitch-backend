"""Run the Nintendo collection as the workflow does, printing the traceback of an
unexpected error (main reports only "collection_error") and the time each kind
of request took (PREVIEW timing)."""
import atexit
import json
import sys
import time
import traceback

import nintendo_backend.collect as collect_module
from nintendo_backend import (chinese_names, exchange_rates, igdb, nintendo_apps, nintendo_codes, nintendo_eshop, nintendo_japan,
                              nintendo_schedule, nintendo_taiwan, nintendo_taiwan_search, official_descriptions,
                              playstation)

timing = {}


def timed(owner, name, label):
    original = getattr(owner, name)

    def wrapper(*args, **kwargs):
        start = time.monotonic()
        try:
            return original(*args, **kwargs)
        finally:
            entry = timing.setdefault(label, [0, 0.0])
            entry[0] += 1
            entry[1] += time.monotonic() - start
    setattr(owner, name, wrapper)


timed(igdb.IGDBClient, "query", "igdb")
timed(playstation.PlayStationStoreClient, "investigate", "playstation (whole)")
timed(official_descriptions.OfficialDescriptionClient, "_fetch", "official pages")
timed(nintendo_taiwan.NintendoTaiwanClient, "fetch", "nintendo taiwan list")
timed(nintendo_schedule.NintendoScheduleClient, "fetch", "nintendo schedules")
timed(nintendo_taiwan_search.NintendoTaiwanSearchClient, "fetch", "nintendo taiwan search")
timed(nintendo_eshop.NintendoPriceClient, "fetch", "eshop prices")
timed(nintendo_eshop.NintendoPriceClient, "sales", "hong kong sale check")
timed(nintendo_japan.NintendoJapanClient, "_read", "japan search")
timed(nintendo_codes.NintendoCodeClient, "read", "us eshop pages")
timed(nintendo_apps.NintendoAppClient, "locate", "program id redirects")
timed(nintendo_apps.NintendoAppClient, "page", "hong kong pages")
timed(exchange_rates.ExchangeRateClient, "fetch", "exchange rates")
timed(chinese_names.SteamNameClient, "_fetch", "steam names")
started = time.monotonic()


@atexit.register
def report():
    print("PREVIEW timing " + json.dumps({"total_seconds": round(time.monotonic() - started, 1),
                                          **{label: {"calls": calls, "seconds": round(seconds, 1)}
                                             for label, (calls, seconds) in sorted(timing.items())}}), flush=True)


original = collect_module.collect


def traced(*args, **kwargs):
    try:
        return original(*args, **kwargs)
    except Exception:
        traceback.print_exc()
        raise


collect_module.collect = traced
sys.exit(collect_module.main(sys.argv[1:]))
