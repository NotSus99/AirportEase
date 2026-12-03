"""Enrich the OpenSky snapshot with route info (origin / destination / operator).

Reads data/flights.json (written by fetch_opensky.py) and writes
data/enriched_flights.json. Lookups are cached in data/routes_cache.json.

Caching rules:
  * A found route is cached and reused.
  * A 404 ("no route known") is cached for EMPTY_TTL_HOURS, then retried.
  * Timeouts / rate limits / other errors are NOT cached, so they retry next run.

Environment overrides:
    INPUT_PATH, OUTPUT_PATH, CACHE_PATH
    MAX_NEW_LOOKUPS      max route requests per run (default 30)
    ALLOW_INSECURE_SSL=1 skip certificate checks
"""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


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

INPUT_FILE = os.getenv("INPUT_PATH", "data/flights.json")
OUTPUT_FILE = os.getenv("OUTPUT_PATH", "data/enriched_flights.json")
CACHE_FILE = os.getenv("CACHE_PATH", "data/routes_cache.json")

EMPTY_TTL_HOURS = 12
MAX_NEW_LOOKUPS = int(os.getenv("MAX_NEW_LOOKUPS", "30"))
LOOKUP_DELAY_SEC = 0.5


def load_cache() -> dict:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Could not read route cache ({e}).", file=sys.stderr)
    return {}


def save_cache(cache: dict) -> None:
    os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, separators=(",", ":"))


def has_route(entry: dict) -> bool:
    return bool(entry and (entry.get("origin") or entry.get("destination")))


def cache_entry_fresh(entry) -> bool:
    """True if we should NOT query again for this callsign."""
    if not entry:
        return False
    if has_route(entry):
        return True
    age_hours = (time.time() - entry.get("checked", 0)) / 3600
    return age_hours < EMPTY_TTL_HOURS


def fetch_route_from_opensky(callsign: str):
    """Query OpenSky /api/routes.

    Returns a dict (possibly with all-None values for 404), or None when the
    lookup failed for a transient reason and should be retried next run.
    """
    url = f"https://opensky-network.org/api/routes?callsign={urllib.parse.quote(callsign.strip())}"
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "opensky-github-pages-demo/1.0")

    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=10) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"origin": None, "destination": None, "operator": None}
        print(f"  Route lookup for {callsign} failed: HTTP {e.code}", file=sys.stderr)
        return None
    except (OSError, ValueError) as e:
        print(f"  Route lookup for {callsign} failed: {e}", file=sys.stderr)
        return None

    route_list = data.get("route") or []
    return {
        "origin": route_list[0] if len(route_list) >= 1 else None,
        "destination": route_list[-1] if len(route_list) >= 2 else None,
        "operator": data.get("operatorIata") or data.get("operatorIcao"),
    }


def print_table(flights: list, limit: int = 10) -> None:
    header = f"{'Callsign':<10} {'Country':<18} {'Route':<12} {'Alt (m)':>7} {'km/h':>5}  Pos"
    print(header)
    print("-" * len(header))
    for f in flights[:limit]:
        callsign = f.get("callsign") or f.get("icao24") or "-"
        country = (f.get("country") or "")[:18]
        route_str = f"{f.get('origin') or '???'}->{f.get('destination') or '???'}"
        alt = "-" if f.get("altitude_m") is None else f["altitude_m"]
        spd = "-" if f.get("speed_kmh") is None else f["speed_kmh"]
        print(
            f"{callsign:<10} {country:<18} {route_str:<12} "
            f"{alt:>7} {spd:>5}  {f.get('lat')}, {f.get('lon')}"
        )
    if len(flights) > limit:
        print(f"... and {len(flights) - limit} more")


def main() -> int:
    if not os.path.exists(INPUT_FILE):
        print(f"Error: '{INPUT_FILE}' not found. Run fetch_opensky.py first.", file=sys.stderr)
        return 1

    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        snapshot = json.load(f)

    cache = load_cache()
    raw_flights = snapshot.get("flights", [])
    lookups = 0
    cache_changed = False

    print(f"Reading '{INPUT_FILE}' ({len(raw_flights)} flights)...")

    enriched = []
    for flight in raw_flights:
        item = dict(flight)
        callsign = item.get("callsign")
        entry = cache.get(callsign) if callsign else None

        if callsign and not cache_entry_fresh(entry) and lookups < MAX_NEW_LOOKUPS:
            print(f"Fetching route for {callsign}...")
            result = fetch_route_from_opensky(callsign)
            lookups += 1
            time.sleep(LOOKUP_DELAY_SEC)
            if result is not None:
                result["checked"] = int(time.time())
                cache[callsign] = result
                entry = result
                cache_changed = True

        entry = entry or {}
        item["origin"] = entry.get("origin")
        item["destination"] = entry.get("destination")
        item["operator"] = entry.get("operator")
        enriched.append(item)

    if cache_changed:
        save_cache(cache)
        print(f"Cache updated ({lookups} lookup(s) this run) -> '{CACHE_FILE}'")

    out = {
        "updated": snapshot.get("updated"),
        "source_time": snapshot.get("source_time"),
        "bbox": snapshot.get("bbox"),
        "total_in_box": snapshot.get("total_in_box", len(enriched)),
        "quota": snapshot.get("quota", {}),
        "flights": enriched,
    }

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)

    print(f"Wrote '{OUTPUT_FILE}'\n")
    print_table(enriched)
    return 0


if __name__ == "__main__":
    sys.exit(main())