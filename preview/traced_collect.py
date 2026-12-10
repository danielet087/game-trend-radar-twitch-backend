"""Run the Nintendo collection as the workflow does, printing the traceback of an
unexpected error (main reports only "collection_error")."""
import sys
import traceback

import nintendo_backend.collect as collect_module

original = collect_module.collect


def traced(*args, **kwargs):
    try:
        return original(*args, **kwargs)
    except Exception:
        traceback.print_exc()
        raise


collect_module.collect = traced
sys.exit(collect_module.main(sys.argv[1:]))
