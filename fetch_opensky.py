"""Fetch live flight data from OpenSky and save a cleaned JSON snapshot.

Usage:
    export OPENSKY_CLIENT_ID=...
    export OPENSKY_CLIENT_SECRET=...
    python fetch_opensky.py

Without credentials it falls back to anonymous access (400 credits/day).
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Optional certifi fallback
try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except (ImportError, Exception):
    SSL_CONTEXT = ssl._create_unverified_context()

# Token endpoint for OpenSky authentication
TOKEN_URL = "https://auth.opensky-network.org/auth/realms/b2c/protocol/openid-connect/token"
STATES_URL = "https://opensky-network.org/api/states/all"

# Bounding box (degrees). Default covers Peninsular Malaysia / Singapore area.
BBOX = {
    "lamin": os.getenv("LAMIN", "1.3400"),
    "lomin": os.getenv("LOMIN", "103.9700"),
    "lamax": os.getenv("LAMAX", "1.3700"),
    "lomax": os.getenv("LOMAX", "104.0000"),
}

OUTPUT_PATH = os.getenv("OUTPUT_PATH", "data/flights.json")


def get_token(client_id: str, client_secret: str) -> str:
    """Exchange client credentials for a short-lived Bearer token."""
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
    ).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=30) as resp:
        return json.load(resp)["access_token"]


def fetch_states(token=None):
    """Call /states/all for the bounding box. Returns (json, remaining_credits)."""
    url = f"{STATES_URL}?{urllib.parse.urlencode(BBOX)}"
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "opensky-github-pages-demo/1.0")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=30) as resp:
        remaining = resp.headers.get("X-Rate-Limit-Remaining")
        return json.load(resp), remaining


def parse_states(raw: dict) -> list:
    """Turn OpenSky's positional arrays into readable dictionaries."""
    flights = []
    for s in raw.get("states") or []:
        lon, lat = s[5], s[6]
        if lon is None or lat is None:
            continue
        velocity = s[9]
        altitude = s[7] if s[7] is not None else s[13]
        flights.append(
            {
                "icao24": s[0],
                "callsign": (s[1] or "").strip() or None,
                "country": s[2],
                "lat": round(lat, 4),
                "lon": round(lon, 4),
                "altitude_m": round(altitude) if altitude is not None else None,
                "speed_kmh": round(velocity * 3.6) if velocity is not None else None,
                "heading_deg": round(s[10]) if s[10] is not None else None,
                "on_ground": bool(s[8]),
            }
        )
    flights.sort(key=lambda f: (f["callsign"] is None, f["callsign"] or ""))
    return flights


def print_table(flights: list) -> None:
    """Print a clean formatted terminal table limited to 10 flights."""
    header = f"{'Callsign':<10} {'Country':<20} {'Alt (m)':>8} {'km/h':>6} {'Hdg':>4}  Pos"
    print(header)
    print("-" * len(header))
    for f in flights:
        alt = "-" if f["altitude_m"] is None else f["altitude_m"]
        spd = "-" if f["speed_kmh"] is None else f["speed_kmh"]
        hdg = "-" if f["heading_deg"] is None else f["heading_deg"]
        print(
            f"{(f['callsign'] or f['icao24']):<10} {(f['country'] or ''):<20} "
            f"{alt:>8} {spd:>6} {hdg:>4}  {f['lat']}, {f['lon']}"
        )


def main() -> int:
    client_id = os.getenv("OPENSKY_CLIENT_ID")
    client_secret = os.getenv("OPENSKY_CLIENT_SECRET")
    token = None

    if client_id and client_secret:
        try:
            print("Authenticating with OpenSky...", file=sys.stderr)
            token = get_token(client_id, client_secret)
        except Exception as e:
            print(f"Warning: Auth failed ({e}). Falling back to anonymous.", file=sys.stderr)
    else:
        print("Using anonymous access (400 daily credits limit)...", file=sys.stderr)

    try:
        raw, remaining = fetch_states(token)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            retry = e.headers.get("X-Rate-Limit-Remaining", "unknown")
            print(f"Out of API credits (429). Retry after: {retry} s", file=sys.stderr)
        else:
            print(f"HTTP error {e.code}: {e.reason}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, KeyError, TimeoutError) as e:
        print(f"Request failed: {e}", file=sys.stderr)
        return 1

    # Extract all matching flights and take only the first 10
    all_flights = parse_states(raw)
    top_10_flights = all_flights[:10]

    snapshot = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_time": raw.get("time"),
        "bbox": BBOX,
        "total_in_box": len(all_flights),
        "quota": {
            "credits_remaining": remaining
        },
        "flights": top_10_flights,
    }

    os.makedirs(os.path.dirname(OUTPUT_PATH) or ".", exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, indent=2, ensure_ascii=False)

    print(f"Found {len(all_flights)} total aircraft in box. Saved top 10 to '{OUTPUT_PATH}'")
    if remaining is not None:
        print(f"API credits remaining: {remaining}")
    print()
    print_table(top_10_flights)
    return 0


if __name__ == "__main__":
    sys.exit(main())