"""Fetch live flight data from OpenSky and save a compact JSON snapshot.

Usage:
    export OPENSKY_CLIENT_ID=...
    export OPENSKY_CLIENT_SECRET=...
    python fetch_opensky.py

Credentials can also come from credentials.json (see load_credentials).
Without credentials it falls back to anonymous access (limited daily credits).

Environment overrides:
    LAMIN / LOMIN / LAMAX / LOMAX   bounding box (default: KLIA area)
    OUTPUT_PATH                     default data/flights.json
    ALLOW_INSECURE_SSL=1            skip certificate checks (only if your
                                    Python has no usable CA store)
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone


def make_ssl_context() -> ssl.SSLContext:
    """Build the SSL context.

    Order: explicit opt-out -> OS certificate store via truststore (if installed)
    -> default context plus certifi's bundle. Trusting the OS store as well lets
    this work behind antivirus/proxies that re-sign HTTPS traffic.
    """
    if os.getenv("ALLOW_INSECURE_SSL") == "1":
        print("Warning: SSL verification disabled.", file=sys.stderr)
        return ssl._create_unverified_context()
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


SSL_CONTEXT = make_ssl_context()

# OpenSky OAuth2 token endpoint (realm is "opensky-network"; an older copy of this script had "b2c")
TOKEN_URL = os.getenv(
    "OPENSKY_TOKEN_URL",
    "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token",
)
STATES_URL = "https://opensky-network.org/api/states/all"

# Bounding box (degrees). Default covers the KLIA (WMKK) area.
BBOX = {
    "lamin": os.getenv("LAMIN", "-11.0000"),
    "lomin": os.getenv("LOMIN", "28.5000"),
    "lamax": os.getenv("LAMAX", "92.0000"),
    "lomax": os.getenv("LOMAX", "141.0000"),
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
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=30) as resp:
            return json.load(resp)["access_token"]
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from the token server. {detail}".strip()) from None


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
        if len(s) < 11:
            continue
        lon, lat = s[5], s[6]
        if lon is None or lat is None:
            continue
        velocity = s[9]
        geo_alt = s[13] if len(s) > 13 else None
        altitude = s[7] if s[7] is not None else geo_alt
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


def print_table(flights: list, limit: int = 10) -> None:
    """Print a formatted terminal table (first `limit` flights only)."""
    header = f"{'Callsign':<10} {'Country':<20} {'Alt (m)':>8} {'km/h':>6} {'Hdg':>4}  Pos"
    print(header)
    print("-" * len(header))
    for f in flights[:limit]:
        alt = "-" if f["altitude_m"] is None else f["altitude_m"]
        spd = "-" if f["speed_kmh"] is None else f["speed_kmh"]
        hdg = "-" if f["heading_deg"] is None else f["heading_deg"]
        print(
            f"{(f['callsign'] or f['icao24']):<10} {(f['country'] or ''):<20} "
            f"{alt:>8} {spd:>6} {hdg:>4}  {f['lat']}, {f['lon']}"
        )
    if len(flights) > limit:
        print(f"... and {len(flights) - limit} more")


def load_credentials():
    """Return (client_id, client_secret) from env vars, else from a JSON file.

    The file defaults to credentials.json in the folder you run the script from
    (override with CREDENTIALS_PATH). Accepted keys (any capitalisation): clientId/clientSecret,
    client_id/client_secret, or OPENSKY_CLIENT_ID/OPENSKY_CLIENT_SECRET.
    """
    client_id = os.getenv("OPENSKY_CLIENT_ID")
    client_secret = os.getenv("OPENSKY_CLIENT_SECRET")
    if client_id and client_secret:
        return client_id.strip(), client_secret.strip()

    path = os.getenv("CREDENTIALS_PATH", "credentials (3).json")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:   # utf-8-sig also accepts a BOM
                data = json.load(f)
            keys = {str(k).lower(): v for k, v in data.items()}   # key names are matched ignoring case
            client_id = keys.get("clientid") or keys.get("client_id") or keys.get("opensky_client_id")
            client_secret = (
                keys.get("clientsecret") or keys.get("client_secret") or keys.get("opensky_client_secret")
            )
            if client_id and client_secret:
                # stray spaces/newlines from copy-paste make the server reject a correct secret
                return str(client_id).strip(), str(client_secret).strip()
            print(f"Warning: '{path}' has no clientId/clientSecret keys.", file=sys.stderr)
        except Exception as e:
            print(f"Warning: could not read '{path}' ({e}).", file=sys.stderr)
    return None, None


def main() -> int:
    client_id, client_secret = load_credentials()
    token = None

    if client_id and client_secret:
        try:
            print("Authenticating with OpenSky...", file=sys.stderr)
            token = get_token(client_id, client_secret)
            print("Authenticated with OpenSky.", file=sys.stderr)
        except Exception as e:
            print(f"Warning: Auth failed ({e}). Falling back to anonymous.", file=sys.stderr)
    else:
        print("Using anonymous access (limited daily credits)...", file=sys.stderr)

    try:
        raw, remaining = fetch_states(token)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            retry = e.headers.get("X-Rate-Limit-Retry-After-Seconds", "unknown")
            print(f"Out of API credits (429). Retry after: {retry} s", file=sys.stderr)
        else:
            print(f"HTTP error {e.code}: {e.reason}", file=sys.stderr)
        return 1
    except (OSError, KeyError, ValueError) as e:
        print(f"Request failed: {e}", file=sys.stderr)
        return 1

    # Keep ALL flights so the website search can find any of them.
    flights = parse_states(raw)

    snapshot = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_time": raw.get("time"),
        "bbox": BBOX,
        "total_in_box": len(flights),
        "quota": {"credits_remaining": remaining},
        "flights": flights,
    }

    os.makedirs(os.path.dirname(OUTPUT_PATH) or ".", exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, separators=(",", ":"), ensure_ascii=False)

    print(f"Saved {len(flights)} aircraft to '{OUTPUT_PATH}'")
    if remaining is not None:
        print(f"API credits remaining: {remaining}")
    print()
    print_table(flights)
    return 0


if __name__ == "__main__":
    sys.exit(main())