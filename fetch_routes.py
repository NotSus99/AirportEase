import json
import os
import ssl
import sys
import urllib.parse
import urllib.request

# Unverified SSL context fallback for Windows/MSYS2 environments
try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except (ImportError, Exception):
    SSL_CONTEXT = ssl._create_unverified_context()

# Reads from raw_flights.json and creates a separate enriched_flights.json
INPUT_FILE = "data/raw_flights.json"
OUTPUT_FILE = "data/enriched_flights.json"
CACHE_FILE = "data/routes_cache.json"


def load_cache() -> dict:
    """Load cached callsign-to-route mappings from disk."""
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Warning: Could not read route cache ({e}).", file=sys.stderr)
    return {}


def save_cache(cache: dict) -> None:
    """Persist route mappings to disk."""
    os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)


def fetch_route_from_opensky(callsign: str) -> dict:
    """Query OpenSky /api/routes endpoint with key fallbacks."""
    url = f"https://opensky-network.org/api/routes?callsign={urllib.parse.quote(callsign.strip())}"
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "opensky-github-pages-demo/1.0")

    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=10) as resp:
            data = json.load(resp)
            route_list = data.get("route", [])
            
            origin = (
                data.get("estDepartureAirport")
                or data.get("operatorIata")
                or (route_list[0] if len(route_list) > 0 else None)
            )
            destination = (
                data.get("estArrivalAirport")
                or (route_list[-1] if len(route_list) > 1 else None)
            )

            return {
                "origin": origin,
                "destination": destination,
                "operator": data.get("operatorIata") or data.get("operatorIcao"),
            }
    except Exception:
        return {"origin": None, "destination": None, "operator": None}


def print_table(flights: list, limit: int = 10) -> None:
    """Print a terminal table matching the fetch_opensky format with routes."""
    header = f"{'Callsign':<10} {'Country':<18} {'Route':<12} {'Alt (m)':>7} {'km/h':>5}  Pos"
    print(header)
    print("-" * len(header))
    for f in flights[:limit]:
        callsign = f.get("callsign") or f.get("icao24") or "-"
        country = (f.get("country") or "")[:18]
        
        origin = f.get("origin") or "???"
        dest = f.get("destination") or "???"
        route_str = f"{origin}->{dest}"

        alt = "-" if f.get("altitude_m") is None else f["altitude_m"]
        spd = "-" if f.get("speed_kmh") is None else f["speed_kmh"]
        
        print(
            f"{callsign:<10} {country:<18} {route_str:<12} "
            f"{alt:>7} {spd:>5}  {f.get('lat')}, {f.get('lon')}"
        )
    if len(flights) > limit:
        print(f"... and {len(flights) - limit} more")


def main():
    if not os.path.exists(INPUT_FILE):
        print(f"Error: '{INPUT_FILE}' not found. Run fetch_opensky.py first.", file=sys.stderr)
        return 1

    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        snapshot = json.load(f)

    cache = load_cache()
    new_cache_entries = 0
    raw_flights = snapshot.get("flights", [])

    print(f"Reading from '{INPUT_FILE}'...")
    print(f"Enriching {len(raw_flights)} flights into '{OUTPUT_FILE}'...")

    enriched_flights = []
    for flight in raw_flights:
        flight_copy = dict(flight)  # Keep raw plane values intact
        callsign = flight_copy.get("callsign")

        if callsign:
            if callsign not in cache:
                print(f"Fetching route for {callsign}...")
                cache[callsign] = fetch_route_from_opensky(callsign)
                new_cache_entries += 1
            
            route = cache[callsign]
            flight_copy["origin"] = route.get("origin")
            flight_copy["destination"] = route.get("destination")
            flight_copy["operator"] = route.get("operator")
        else:
            flight_copy["origin"] = None
            flight_copy["destination"] = None
            flight_copy["operator"] = None

        enriched_flights.append(flight_copy)

    # Save route lookup cache if new entries were added
    if new_cache_entries > 0:
        save_cache(cache)
        print(f"Added {new_cache_entries} new callsign lookup(s) to '{CACHE_FILE}'")

    # Build full snapshot mirroring raw_flights.json structure
    enriched_snapshot = {
        "updated": snapshot.get("updated"),
        "source_time": snapshot.get("source_time"),
        "bbox": snapshot.get("bbox"),
        "total_in_box": snapshot.get("count") or snapshot.get("total_in_box", len(enriched_flights)),
        "quota": snapshot.get("quota", {}),
        "flights": enriched_flights,
    }

    # Write out to NEW JSON file
    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(enriched_snapshot, f, indent=2, ensure_ascii=False)

    print(f"Successfully created brand-new file: '{OUTPUT_FILE}'\n")
    print_table(enriched_flights, limit=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())