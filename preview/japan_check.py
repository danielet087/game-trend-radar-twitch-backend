"""A few Nintendo Japan searches for the PR's odd cases (2026-12-09): every
field of each item. Read only, 8 requests. Prints CHECK lines."""
import json
import time

import requests

JP = "https://search.nintendo.jp/nintendo_soft/search.json"
session = requests.Session()
session.trust_env = False
SKIP = {"iurl", "img", "screenshot", "text", "dtext", "spec", "smovie"}

for tag, params in [("hell_code", {"fq": "icode_s:ABTU*", "limit": 50}),
                    ("hell_name", {"q": "ヘル・イズ・アス", "limit": 50}),
                    ("cod_code", {"fq": "icode_s:AA8K*", "limit": 50}),
                    ("cod_name", {"q": "Call of Duty", "limit": 50}),
                    ("re3_code", {"fq": "icode_s:AB77*", "limit": 50}),
                    ("witcher_code", {"fq": "icode_s:ACJT*", "limit": 50}),
                    ("golf_name", {"q": "スーパー・バトル・ゴルフ", "limit": 50}),
                    ("007_name", {"q": "007 ファーストライト", "limit": 50})]:
    time.sleep(1.0)
    try:
        response = session.get(JP, params=params, timeout=20, allow_redirects=False)
        document = response.json() if response.status_code == 200 else {"http": response.status_code}
    except (requests.RequestException, ValueError) as error:
        document = {"error": type(error).__name__}
    result = document.get("result") or {}
    items = [{key: value for key, value in item.items() if key not in SKIP and not key.startswith("_")}
             for item in result.get("items") or []]
    print("CHECK " + json.dumps({"tag": tag, "params": params, "total": result.get("total"),
                                 "reply": None if result else str(document)[:200], "items": items[:15]}, ensure_ascii=False), flush=True)
