"""Fetch airport departure and arrival schedules from AeroDataBox (via RapidAPI).

Includes flight times, delays, terminals, gates, and baggage claim belts.

Usage:
    export RAPIDAPI_KEY="your_api_key_here"
    python fetch_schedules.py

Saves output to data/schedules.json.
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Unverified SSL context fallback for Windows/MSYS2 environments
try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except (ImportError, Exception):
    SSL_CONTEXT = ssl._create_unverified_context()

# AeroDataBox RapidAPI Configuration
RAPIDAPI_KEY = os.getenv("RAPIDAPI_KEY")
if not RAPIDAPI_KEY and os.path.exists("aerodata.json"):
    with open("aerodata.json", "r") as f:
        config = json.load(f)
        RAPIDAPI_KEY = config.get("rapidapi_key")
RAPIDAPI_HOST = "aerodatabox.p.rapidapi.com"
AIRPORT_ICAO = os.getenv("AIRPORT_ICAO", "WSSS")  # Default: Singapore Changi (WSSS)
OUTPUT_FILE = os.getenv("OUTPUT_PATH", "data/schedules.json")
MONTHLY_FREE_QUOTA = 400

ENDPOINT_URL = f"https://{RAPIDAPI_HOST}/flights/airports/icao/{AIRPORT_ICAO}"


def fetch_airport_fids(icao: str, api_key: str) -> dict:
    """Query AeroDataBox FIDS endpoint for departures and arrivals."""
    params = {
        "direction": "Both",
        "withLeg": "true",
        "withCancelled": "true",
        "withCodeshared": "false",
        "withCargo": "false",
        "withPrivate": "false",
    }
    url = f"{ENDPOINT_URL}?{urllib.parse.urlencode(params)}"
    
    req = urllib.request.Request(url)
    req.add_header("X-RapidAPI-Key", api_key)
    req.add_header("X-RapidAPI-Host", RAPIDAPI_HOST)
    req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")

    print(f"Querying AeroDataBox API for airport '{icao}'...")
    with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=20) as resp:
        return json.load(resp)


def calculate_delay_minutes(scheduled_iso: str, revised_iso: str) -> int:
    """Calculate flight delay in minutes between scheduled and revised UTC times."""
    if not scheduled_iso or not revised_iso:
        return 0
    try:
        # Clean ISO timestamps for parsing
        s_clean = scheduled_iso.replace("Z", "").split("+")[0].split(".")[0]
        r_clean = revised_iso.replace("Z", "").split("+")[0].split(".")[0]
        
        fmt = "%Y-%m-%dT%H:%M:%S"
        t_sched = datetime.strptime(s_clean, fmt)
        t_rev = datetime.strptime(r_clean, fmt)
        
        diff = int((t_rev - t_sched).total_seconds() / 60)
        return max(0, diff)  # Return 0 if on-time or early
    except Exception:
        return 0


def parse_schedule_items(raw_flights: list, flight_type: str) -> list:
    """Format departure or arrival flight entries into rich structured dictionaries."""
    parsed = []
    for item in raw_flights or []:
        callsign = item.get("callSign") or item.get("number")
        if not callsign:
            continue

        airline = item.get("airline", {}).get("name")
        status = item.get("status")
        
        dep_info = item.get("departure", {})
        arr_info = item.get("arrival", {})
        info_block = dep_info if flight_type == "departure" else arr_info

        scheduled_utc = info_block.get("scheduledTimeUtc")
        revised_utc = info_block.get("revisedTimeUtc") or info_block.get("actualTimeUtc")
        
        # Calculate delay minutes
        delay_min = calculate_delay_minutes(scheduled_utc, revised_utc)

        # Route info
        origin = dep_info.get("airport", {}).get("iata") or dep_info.get("airport", {}).get("icao")
        destination = arr_info.get("airport", {}).get("iata") or arr_info.get("airport", {}).get("icao")

        # Facilities info
        terminal = info_block.get("terminal")
        gate = info_block.get("gate")
        baggage_belt = arr_info.get("baggageBelt") if flight_type == "arrival" else None

        parsed.append({
            "type": flight_type,
            "flight_number": item.get("number"),
            "callsign": callsign.strip(),
            "airline": airline,
            "status": status,
            "origin": origin,
            "destination": destination,
            "scheduled_utc": scheduled_utc,
            "estimated_utc": revised_utc or scheduled_utc,
            "delay_minutes": delay_min,
            "terminal": terminal,
            "gate": gate,
            "baggage_belt": baggage_belt,
        })
    return parsed


def print_table(schedules: list, limit: int = 10) -> None:
    """Print terminal summary matching the other pipeline script tables."""
    header = f"{'Type':<5} {'Callsign':<9} {'Route':<11} {'Status':<11} {'Delay':<7} {'Gate':<6} {'Belt'}"
    print(header)
    print("-" * len(header))
    for s in schedules[:limit]:
        ftype = "DEP" if s["type"] == "departure" else "ARR"
        route = f"{s['origin'] or '??'}->{s['destination'] or '??'}"
        callsign = (s["callsign"] or s["flight_number"] or "-")[:9]
        status = (s["status"] or "Scheduled")[:11]
        delay = f"+{s['delay_minutes']}m" if s["delay_minutes"] > 0 else "On Time"
        gate = s["gate"] or "-"
        belt = s["baggage_belt"] or "-"
        
        print(f"{ftype:<5} {callsign:<9} {route:<11} {status:<11} {delay:<7} {gate:<6} {belt}")

    if len(schedules) > limit:
        print(f"... and {len(schedules) - limit} more entries")


def main() -> int:
    if not RAPIDAPI_KEY:
        print("Error: 'RAPIDAPI_KEY' environment variable is not set.", file=sys.stderr)
        print("Run: export RAPIDAPI_KEY=\"your_key_here\"", file=sys.stderr)
        return 1

    try:
        raw_data = fetch_airport_fids(AIRPORT_ICAO, RAPIDAPI_KEY)
    except urllib.error.HTTPError as e:
        print(f"HTTP Error {e.code}: {e.reason}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Failed to fetch schedule data: {e}", file=sys.stderr)
        return 1

    departures = parse_schedule_items(raw_data.get("departures"), "departure")
    arrivals = parse_schedule_items(raw_data.get("arrivals"), "arrival")
    all_schedules = departures + arrivals

    snapshot = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "airport": AIRPORT_ICAO,
        "total_departures": len(departures),
        "total_arrivals": len(arrivals),
        "schedules": all_schedules,
    }

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=2, ensure_ascii=False)

    print(f"Successfully saved {len(all_schedules)} schedule entries to '{OUTPUT_FILE}'\n")
    print_table(all_schedules, limit=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())