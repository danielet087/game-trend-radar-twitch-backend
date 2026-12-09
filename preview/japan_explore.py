"""What Nintendo Japan's software search can answer by software code, and the
codes Nintendo Taiwan gives the same games: read-only, about 30 requests.
Prints EXPLORE lines.
"""
import json
import time

import requests

JP = "https://search.nintendo.jp/nintendo_soft/search.json"
TW = "https://www.nintendo.com/tw/api/search"
session = requests.Session()
session.trust_env = False
count = {"n": 0}


def get(url, params):
    if count["n"]:
        time.sleep(1.0)
    count["n"] += 1
    try:
        response = session.get(url, params=params, timeout=20, allow_redirects=False)
    except requests.RequestException as error:
        return {"error": type(error).__name__}
    if response.status_code != 200:
        return {"http": response.status_code}
    try:
        return response.json()
    except ValueError:
        return {"not_json": response.text[:200]}


def japan(tag, params):
    document = get(JP, params)
    result = document.get("result") if isinstance(document, dict) else None
    items = (result or {}).get("items") or []
    print("EXPLORE " + json.dumps({"tag": tag, "params": params, "total": (result or {}).get("total"), "reply": None if result else str(document)[:200],
                                   "items": [{key: item.get(key) for key in ("title", "hard", "sform", "sctg", "sdate", "icode", "nsuid", "ssitu")}
                                             for item in items[:12]]}, ensure_ascii=False), flush=True)


# 1. Codes: a prefix, several codes at once.
for tag, query in [("prefix", "icode_s:ACPE*"), ("or_group", "icode_s:(ABVTA OR ACPEA)"), ("or_fields", "icode_s:ABVTA OR icode_s:ACPEA"),
                   ("prefix_ns", "icode_s:BUZX*"), ("lowercase", "icode_s:abvta"), ("prefix_hard", "icode_s:AB3S*")]:
    japan(tag, {"fq": query, "limit": 50})
japan("prefix_with_hard", {"fq": "icode_s:AB3S*", "opt_hard": "1_HAC", "limit": 50})

# 2. Nintendo Taiwan's own data for the same games: title, hardware, code, title ID, days.
codes = set()
for name in ["Persona 4 Revival", "Phantom Echoes", "LEAGUE-MAN", "TAG FORCE GX", "Armatus", "密特羅德", "ZELDA無雙", "古墓奇兵",
             "Melty Blood", "Wo Long"]:
    document = get(TW, {"k": name, "directory": "software", "size": 50, "p": 1})
    items = (document or {}).get("items") or [] if isinstance(document, dict) else []
    rows = [{key: item.get(key) for key in ("title", "region", "hardwareCategory", "softCode", "nsuid", "releaseDate",
                                            "releaseDatePackage", "releaseDateDownload", "category")}
            for item in items if isinstance(item, dict) and item.get("region") == "taiwan"][:8]
    print("EXPLORE " + json.dumps({"tag": "taiwan:" + name, "total": (document or {}).get("total") if isinstance(document, dict) else None,
                                   "reply": None if items else str(document)[:200], "rows": rows}, ensure_ascii=False), flush=True)
    codes |= {str(row["softCode"]).upper() for row in rows if isinstance(row.get("softCode"), str) and len(row["softCode"]) == 5}

# 3. Nintendo Japan by each Taiwan code, exact and as the same software.
for code in sorted(codes)[:12]:
    japan("tw_code:" + code, {"fq": f"icode_s:{code}", "limit": 50})
    japan("tw_prefix:" + code[:4], {"fq": f"icode_s:{code[:4]}*", "limit": 50})
print("EXPLORE " + json.dumps({"tag": "requests", "count": count["n"]}))
