"""What Nintendo Japan's software search can answer: read-only, about 40 requests.

Prints EXPLORE lines: the reply's fields, whether it can list upcoming games by
hardware or find a software code, and every item some searches returned.
"""
import json
import time

import requests

URL = "https://search.nintendo.jp/nintendo_soft/search.json"
session = requests.Session()
session.trust_env = False
count = {"n": 0}


def get(params):
    if count["n"]:
        time.sleep(1.0)
    count["n"] += 1
    try:
        response = session.get(URL, params=params, timeout=15, allow_redirects=False)
    except requests.RequestException as error:
        return {"error": type(error).__name__}
    if response.status_code != 200:
        return {"http": response.status_code, "body": response.text[:200]}
    try:
        return response.json()
    except ValueError:
        return {"not_json": response.text[:200]}


def brief(item):
    return {key: item.get(key) for key in ("title", "hard", "sform", "sctg", "sdate", "dsdate", "icode", "nsuid", "ssitu", "maker")}


def show(tag, params, items=8):
    document = get(params)
    result = document.get("result") if isinstance(document, dict) else None
    if not isinstance(result, dict):
        print("EXPLORE " + json.dumps({"tag": tag, "params": params, "reply": str(document)[:300]}, ensure_ascii=False), flush=True)
        return document
    found = result.get("items") or []
    print("EXPLORE " + json.dumps({"tag": tag, "params": params, "total": result.get("total"), "count": len(found),
                                   "items": [brief(item) for item in found[:items]]}, ensure_ascii=False), flush=True)
    return document


# 1. The reply's fields.
document = show("fields", {"q": "Armatus", "limit": 50})
items = ((document or {}).get("result") or {}).get("items") or []
print("EXPLORE " + json.dumps({"tag": "item_fields", "document_keys": sorted((document or {}).keys()),
                               "result_keys": sorted(((document or {}).get("result") or {}).keys()),
                               "first_item": items[0] if items else None}, ensure_ascii=False), flush=True)

# 2. Listing or filtering without a name.
for tag, params in [
        ("list_ns2", {"opt_hard": "05_BEE", "limit": 50, "sort": "sodate asc"}),
        ("list_ns2_preorder", {"opt_sshow": 1, "opt_hard": "05_BEE", "fq": "ssitu_s:preorder", "limit": 50, "sort": "sodate asc"}),
        ("list_ns2_all_q", {"q": "*", "opt_hard": "05_BEE", "limit": 50, "sort": "sodate desc"}),
        ("fq_icode_s", {"fq": "icode_s:ABVTA", "limit": 50}),
        ("fq_icode", {"fq": "icode:ABVTA", "limit": 50}),
        ("q_star_fq_icode_s", {"q": "*", "fq": "icode_s:ABVTA", "limit": 50}),
        ("q_icode_prefix", {"q": "ABVT*", "limit": 50}),
        ("fq_sodate", {"fq": "sodate_s:[20270101 TO 20270331]", "opt_hard": "05_BEE", "limit": 50, "sort": "sodate asc"}),
        ("list_ns2_page2", {"opt_hard": "05_BEE", "limit": 50, "page": 2, "sort": "sodate asc"})]:
    show(tag, params)

# 3. Japanese names IGDB does not have.
for name in ["ゼルダ無双", "メトロイド", "ペルソナ4", "ペルソナ４", "陰の実力者", "MELTY BLOOD", "ウォーロン", "イース8", "イースVIII",
             "遊戯王", "スーパーバトルゴルフ", "007 ファーストライト", "トロピコ", "トライン", "ドームキーパー", "Among Us",
             "でびるコネクショん", "でびるコネクション"]:
    show("name:" + name, {"q": name, "limit": 50}, items=12)

# 4. Every item some of today's searches returned (the ones with no near title).
for name in ["Ravenswatch", "Hark the Ghoul", "Storyteller", "Cassette Beasts 2002", "でびコネ", "Ys VIII: Lacrimosa of Dana",
             "007 퍼스트 라이트", "Everything Is Crab"]:
    show("all:" + name, {"q": name, "limit": 50}, items=20)
print("EXPLORE " + json.dumps({"tag": "requests", "count": count["n"]}))
