"""Read-only check (2026-12-22): which IGDB release-date statuses lie behind the
console versions the site shows.

The console backend drops only cancelled and rumoured IGDB dates, so a patch,
a compatibility release or a server shutdown would be read as a launch. This
prints every IGDB release date of the public console games on NS, NS2 and PS5
with its status, so the rows the site dates from IGDB can be checked by hand.

It reads the live site's public console file and IGDB. Nothing is written
anywhere. The credentials come from the environment and are never printed.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SITE_FILE = "https://radar.gametrend.workers.dev/game-trend-radar/data/nintendo_upcoming.json"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
API = "https://api.igdb.com/v4/"
PLATFORMS = {130: "NS", 167: "PS5", 508: "NS2"}
FIELDS = ("id,name,release_dates.id,release_dates.platform,release_dates.date,release_dates.human,"
          "release_dates.date_format.format,release_dates.release_region.region,release_dates.status.name")


def fetch(url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        # The status only: an error body or URL could repeat what was sent.
        raise SystemExit(f"request failed: HTTP {error.code}") from None
    except urllib.error.URLError:
        raise SystemExit("request failed: network error") from None


def main():
    client_id = os.environ.get("TWITCH_CLIENT_ID", "").strip()
    secret = os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    if not client_id or not secret:
        raise SystemExit("missing IGDB credentials")
    site = fetch(SITE_FILE, headers={"User-Agent": "radar-readonly-check"})
    ids = sorted({row["igdb_id"] for row in site["games"] + site["undated_games"] if isinstance(row.get("igdb_id"), int)})
    print(f"SITE generated_at={site.get('generated_at')} games={len(site['games'])} undated={len(site['undated_games'])} ids={len(ids)}")

    token = fetch(TOKEN_URL, data=urllib.parse.urlencode({
        "client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"}).encode())["access_token"]
    headers = {"Client-ID": client_id, "Authorization": "Bearer " + token, "Accept": "application/json"}

    def query(endpoint, text):
        time.sleep(0.4)
        return fetch(API + endpoint, data=text.encode("utf-8"), headers=headers)

    for row in query("release_date_statuses", "fields id,name,description; sort id asc; limit 50;"):
        print("S\t" + json.dumps([row.get("id"), row.get("name"), row.get("description")], ensure_ascii=False))

    games = records = 0
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        rows = query("games", f"fields {FIELDS}; where id = ({','.join(map(str, batch))}); sort id asc; limit 100;")
        for game in rows:
            games += 1
            for date in game.get("release_dates") or []:
                platform = date.get("platform")
                if platform not in PLATFORMS:
                    continue
                records += 1
                print("R\t" + json.dumps([
                    game["id"], game.get("name"), PLATFORMS[platform], date.get("date"), date.get("human"),
                    (date.get("date_format") or {}).get("format"), (date.get("release_region") or {}).get("region"),
                    (date.get("status") or {}).get("name")], ensure_ascii=False))
    print(f"DONE games={games} of {len(ids)} console_release_dates={records}")
    if games != len(ids):
        sys.exit("some games were not returned")


if __name__ == "__main__":
    main()
