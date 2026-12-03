"""Fetch airport departure and arrival schedules from AeroDataBox (via RapidAPI).

Includes flight times, delays, terminals, gates, and baggage claim belts.

Usage:
    export RAPIDAPI_KEY="your_api_key_here"   # or put it in aerodata.json
    python fetch_schedules.py

Without a key the script skips (AeroDataBox has no anonymous access) and
leaves any existing data/schedules.json untouched.

Saves output to data/schedules.json.

Environment overrides:
    AIRPORT_ICAO   default WMKK (KLIA)
    AIRPORT_IATA   optional, used to label the queried airport (e.g. KUL)
    OUTPUT_PATH    default data/schedules.json
    DEBUG_RAW=1    print the first raw departure item so you can check field names
    ALLOW_INSECURE_SSL=1  skip certificate checks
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

# ---------- config ----------
def load_api_key():
    """Return (key, searched_paths). Env var first, then aerodata.json.

    aerodata.json is looked for in the current folder and next to this script.
    Accepted keys: rapidapi_key, RAPIDAPI_KEY, X-RapidAPI-Key, key.
    """
    key = os.getenv("RAPIDAPI_KEY")
    if key:
        return key, []
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.abspath("aerodata.json"),
        os.path.join(script_dir, "aerodata.json"),
    ]
    searched = []
    for path in dict.fromkeys(candidates):  # unique, keep order
        searched.append(path)
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"Warning: could not read {path} ({e})", file=sys.stderr)
            continue
        key = (
            data.get("rapidapi_key")
            or data.get("RAPIDAPI_KEY")
            or data.get("X-RapidAPI-Key")
            or data.get("key")
        )
        if key:
            return key, searched
        print(f"Warning: {path} found but has no 'rapidapi_key' entry.", file=sys.stderr)
    return None, searched


RAPIDAPI_KEY, KEY_SEARCHED = load_api_key()
RAPIDAPI_HOST = "aerodatabox.p.rapidapi.com"
AIRPORT_ICAO = os.getenv("AIRPORT_ICAO", "WMKK").upper()
OUTPUT_FILE = os.getenv("OUTPUT_PATH", "data/schedules.json")

ENDPOINT_URL = f"https://{RAPIDAPI_HOST}/flights/airports/icao/{AIRPORT_ICAO}"

# Small lookup so the queried airport can be shown as IATA, matching the other end.
IATA_HINTS = {
    "WMKK": "KUL", "WMKP": "PEN", "WMKL": "LGK", "WMKJ": "JHB", "WMSA": "SZB",
    "WBKK": "BKI", "WBGG": "KCH", "WSSS": "SIN", "VTBS": "BKK", "VTBD": "DMK",
    "VTSP": "HKT", "WIII": "CGK", "WADD": "DPS", "RPLL": "MNL", "RPVM": "CEB",
    "VVNB": "HAN", "VVTS": "SGN", "VDPP": "PNH", "VLVT": "VTE", "VYYY": "RGN",
    "WBSB": "BWN",
}
QUERIED_CODE = os.getenv("AIRPORT_IATA") or IATA_HINTS.get(AIRPORT_ICAO) or AIRPORT_ICAO
QUERIED_CODES = {AIRPORT_ICAO, QUERIED_CODE}


# ---------- API ----------
def fetch_airport_fids(api_key: str):
    """Query AeroDataBox FIDS endpoint. Returns (json, quota_headers)."""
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

    print(f"Querying AeroDataBox API for airport '{AIRPORT_ICAO}'...")
    with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=20) as resp:
        quota = {k.lower(): v for k, v in resp.headers.items() if k.lower().startswith("x-ratelimit")}
        return json.load(resp), quota


# ---------- parsing helpers ----------
def pick_time(block: dict, *names: str):
    """Return a UTC time string from either {name: {"utc": ...}} or flat '<name>Utc'."""
    for name in names:
        value = block.get(name)
        if isinstance(value, dict) and value.get("utc"):
            return value["utc"]
        flat = block.get(name + "Utc")
        if flat:
            return flat
    return None


def parse_utc(text: str) -> datetime:
    """Parse '2026-11-24 10:30Z' or '2026-11-24T10:30:00Z' (UTC) into a datetime."""
    cleaned = text.replace("Z", "").replace(" ", "T").split("+")[0]
    return datetime.fromisoformat(cleaned[:19])


def calculate_delay_minutes(scheduled, revised) -> int:
    """Delay in minutes between scheduled and revised UTC times (0 if early/unknown)."""
    if not scheduled or not revised:
        return 0
    try:
        diff = int((parse_utc(revised) - parse_utc(scheduled)).total_seconds() / 60)
        return max(0, diff)
    except Exception:
        return 0


def airport_code(block) -> str:
    airport = (block or {}).get("airport") or {}
    return airport.get("iata") or airport.get("icao")


def other_airport_code(block):
    """Airport code of a block, but only if it is NOT the queried airport."""
    code = airport_code(block)
    return None if code in QUERIED_CODES else code


def build_callsign(item: dict):
    """Callsign as OpenSky would show it, e.g. flight 'MH 370' (airline ICAO MAS) -> 'MAS370'."""
    explicit = (item.get("callSign") or "").strip()
    if explicit:
        return explicit
    number = (item.get("number") or "").strip()
    digits = "".join(ch for ch in number if ch.isdigit())
    icao = (item.get("airline") or {}).get("icao")
    if icao and digits:
        return f"{icao}{digits}"
    return number.replace(" ", "") or None


def parse_schedule_items(raw_flights: list, flight_type: str) -> list:
    """Format departure or arrival entries into structured dictionaries."""
    parsed = []
    for item in raw_flights or []:
        callsign = build_callsign(item)
        if not callsign:
            continue

        airline = item.get("airline") or {}
        movement = item.get("movement") or {}
        dep = item.get("departure") or {}
        arr = item.get("arrival") or {}

        if flight_type == "departure":
            side = dep or movement  # the side at the queried airport
            origin = airport_code(dep) or QUERIED_CODE
            destination = airport_code(arr) or other_airport_code(movement)
        else:
            side = arr or movement
            origin = airport_code(dep) or other_airport_code(movement)
            destination = airport_code(arr) or QUERIED_CODE

        scheduled_utc = pick_time(side, "scheduledTime")
        revised_utc = pick_time(side, "revisedTime", "actualTime", "predictedTime")

        parsed.append({
            "type": flight_type,
            "flight_number": (item.get("number") or "").strip() or None,
            "callsign": callsign.strip(),
            "airline": airline.get("name"),
            "airline_icao": airline.get("icao"),
            "status": item.get("status"),
            "origin": origin,
            "destination": destination,
            "scheduled_utc": scheduled_utc,
            "estimated_utc": revised_utc or scheduled_utc,
            "delay_minutes": calculate_delay_minutes(scheduled_utc, revised_utc),
            "terminal": side.get("terminal"),
            "gate": side.get("gate"),
            "baggage_belt": side.get("baggageBelt") if flight_type == "arrival" else None,
        })
    return parsed


def print_table(schedules: list, limit: int = 10) -> None:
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
        # AeroDataBox has no anonymous mode, so skip instead of failing.
        print("No AeroDataBox key found - skipping schedules (no anonymous access exists).")
        if KEY_SEARCHED:
            print("Looked for aerodata.json in:", file=sys.stderr)
            for p in KEY_SEARCHED:
                print(f"  {p}", file=sys.stderr)
        print("Or set the RAPIDAPI_KEY environment variable.", file=sys.stderr)
        if os.path.exists(OUTPUT_FILE):
            print(f"Keeping existing '{OUTPUT_FILE}'.")
        else:
            print("No schedules file written; the site will show live flights only.")
        return 0

    try:
        raw_data, quota = fetch_airport_fids(RAPIDAPI_KEY)
    except urllib.error.HTTPError as e:
        print(f"HTTP Error {e.code}: {e.reason}", file=sys.stderr)
        if e.code == 429:
            print("Rate limit / monthly quota reached.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"Failed to fetch schedule data: {e}", file=sys.stderr)
        return 1

    if os.getenv("DEBUG_RAW") == "1":
        sample = (raw_data.get("departures") or raw_data.get("arrivals") or [None])[0]
        print("--- raw first item ---")
        print(json.dumps(sample, indent=2))
        print("--- end raw ---")

    departures = parse_schedule_items(raw_data.get("departures"), "departure")
    arrivals = parse_schedule_items(raw_data.get("arrivals"), "arrival")
    all_schedules = sorted(departures + arrivals, key=lambda s: s["scheduled_utc"] or "")

    snapshot = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "airport": AIRPORT_ICAO,
        "total_departures": len(departures),
        "total_arrivals": len(arrivals),
        "quota": quota,
        "schedules": all_schedules,
    }

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, separators=(",", ":"), ensure_ascii=False)

    print(f"Saved {len(all_schedules)} schedule entries to '{OUTPUT_FILE}'")
    if quota:
        print(f"Quota headers: {quota}")
    print()
    print_table(all_schedules)
    return 0


if __name__ == "__main__":
    sys.exit(main())