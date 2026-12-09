"""Call of Duty on Nintendo Japan (2026-12-09): every full item under AA8K and
the Japan prices of its products. Read only, 3 requests. Prints CHECK lines."""
import json
import time

import requests

JP = "https://search.nintendo.jp/nintendo_soft/search.json"
PRICE = "https://api.ec.nintendo.com/v1/price"
session = requests.Session()
session.trust_env = False
KEEP = ("title", "hard", "sform", "sctg", "sdate", "pdate", "ssitu", "icode", "nsuid", "id", "price", "dprice",
        "current_price", "maker", "url", "url2", "cnsuid", "apps", "upgrade")


def get(url, params):
    time.sleep(1.0)
    try:
        response = session.get(url, params=params, timeout=20, allow_redirects=False)
        return response.json() if response.status_code == 200 else {"http": response.status_code}
    except (requests.RequestException, ValueError) as error:
        return {"error": type(error).__name__}


document = get(JP, {"fq": "icode_s:AA8K*", "limit": 50})
items = (document.get("result") or {}).get("items") or []
print("CHECK " + json.dumps({"tag": "cod_all", "total": (document.get("result") or {}).get("total"),
                             "items": [{key: item.get(key) for key in KEEP} for item in items]}, ensure_ascii=False), flush=True)
ids = sorted({str(item.get("nsuid")) for item in items if item.get("nsuid")})
for chunk in (ids[:50],):
    prices = get(PRICE, {"country": "JP", "lang": "ja", "ids": ",".join(chunk)})
    print("CHECK " + json.dumps({"tag": "cod_prices", "reply": prices}, ensure_ascii=False), flush=True)
document = get(JP, {"q": "Modern Warfare", "limit": 50})
items = (document.get("result") or {}).get("items") or []
print("CHECK " + json.dumps({"tag": "mw_name", "total": (document.get("result") or {}).get("total"),
                             "items": [{key: item.get(key) for key in KEEP} for item in items]}, ensure_ascii=False), flush=True)
