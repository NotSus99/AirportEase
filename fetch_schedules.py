"""Fetch airport departure and arrival schedules from AeroDataBox (via RapidAPI),
for several airports, one file each: data/schedules/<IATA>.json

Which airports?  Those marked  "schedules": true  in airports.json, or the ones
you name on the command line.

Why several airports?  A route search such as KUL -> SIN only needs ONE of the two
airports to be covered: KUL's departures list the destination, and SIN's arrivals
list the origin. Cover your busiest airports and most routes become searchable.

Usage:
    python fetch_schedules.py                 airports flagged in airports.json
    python fetch_schedules.py KUL SIN PEN     only these (IATA, ICAO or local name)
    python fetch_schedules.py --force KUL     fetch even if the file is recent

Every airport costs at least one API call, and the free tier is small, so files
younger than MIN_AGE_HOURS (default 20,
so at most one refresh per day; 20 rather than 24 so a daily run is never skipped by a few minutes) are skipped unless you use --force.

Environment overrides:
    RAPIDAPI_KEY / aerodata.json   your AeroDataBox key (no anonymous mode exists)
    AIRPORTS_PATH                  default airports.json
    SCHEDULES_OUT_DIR              default data/schedules
    MIN_AGE_HOURS                  default 20
    AIRPORT_ICAO                   used only if no airport is flagged or named
    DEBUG_RAW=1                    print the first raw item of each airport
    ALLOW_INSECURE_SSL=1           skip certificate checks
"""

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone


def make_ssl_context() -> ssl.SSLContext:
    """Opt-out -> OS certificate store (truststore) -> default + certifi."""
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


# ---------- API key ----------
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

# ---------- config ----------
REGISTRY_PATH = os.getenv("AIRPORTS_PATH", "data/airports.json")
OUT_DIR = os.getenv("SCHEDULES_OUT_DIR", "data/schedules")
MIN_AGE_HOURS = float(os.getenv("MIN_AGE_HOURS", "20"))
FALLBACK_ICAO = os.getenv("AIRPORT_ICAO", "WMKK").upper()
CALL_DELAY_SEC = 1.5


# ---------- airport registry ----------
def norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def load_registry() -> list:
    try:
        with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else data.get("airports", [])
    except Exception as e:
        print(f"Warning: could not read '{REGISTRY_PATH}' ({e}).", file=sys.stderr)
        return []


def find_airport(registry: list, code: str):
    key = norm(code)
    for ap in registry:
        names = [ap.get("iata"), ap.get("icao")] + list(ap.get("aliases") or [])
        if key in {norm(n) for n in names if n}:
            return ap
    return None


def resolve_targets(registry: list, codes: list) -> list:
    if codes:
        targets = []
        for code in codes:
            ap = find_airport(registry, code)
            if ap:
                targets.append(ap)
            else:
                # unknown names are refused so a typo never spends an API call
                print(f"'{code}' is not in {REGISTRY_PATH}; add it there first.", file=sys.stderr)
        return targets
    flagged = [a for a in registry if a.get("schedules")]
    if flagged:
        return flagged
    ap = find_airport(registry, FALLBACK_ICAO)
    return [ap or {"icao": FALLBACK_ICAO, "iata": FALLBACK_ICAO}]


# ---------- API ----------
def fetch_airport_fids(icao: str, api_key: str):
    """Query AeroDataBox FIDS endpoint. Returns (json, quota_headers)."""
    params = {
        "direction": "Both",
        "withLeg": "true",
        "withCancelled": "true",
        "withCodeshared": "false",
        "withCargo": "false",
        "withPrivate": "false",
    }
    url = f"https://{RAPIDAPI_HOST}/flights/airports/icao/{icao}?{urllib.parse.urlencode(params)}"

    req = urllib.request.Request(url)
    req.add_header("X-RapidAPI-Key", api_key)
    req.add_header("X-RapidAPI-Host", RAPIDAPI_HOST)
    req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")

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


def airport_code(block):
    airport = (block or {}).get("airport") or {}
    return airport.get("iata") or airport.get("icao")


def other_airport_code(block, own_codes: set):
    """Airport code of a block, but only if it is NOT the airport being queried."""
    code = airport_code(block)
    return None if code in own_codes else code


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


def parse_schedule_items(raw_flights: list, flight_type: str, own_code: str, own_codes: set) -> list:
    """Format departure or arrival entries into structured dictionaries.

    own_code / own_codes describe the airport that was queried, used when the API
    only gives the OTHER end of the flight.
    """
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
            origin = airport_code(dep) or own_code
            destination = airport_code(arr) or other_airport_code(movement, own_codes)
        else:
            side = arr or movement
            origin = airport_code(dep) or other_airport_code(movement, own_codes)
            destination = airport_code(arr) or own_code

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


def print_table(schedules: list, limit: int = 5) -> None:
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


# ---------- per-airport fetch ----------
def is_fresh(path: str) -> bool:
    if not os.path.exists(path):
        return False
    return (time.time() - os.path.getmtime(path)) / 3600 < MIN_AGE_HOURS


def fetch_one(ap: dict, force: bool) -> str:
    """Returns 'ok', 'skipped', 'failed' or 'quota' (stop the whole run)."""
    icao = ap["icao"]
    iata = ap.get("iata") or icao
    path = os.path.join(OUT_DIR, f"{iata}.json")

    if is_fresh(path) and not force:
        print(f"{iata}: file is less than {MIN_AGE_HOURS:g} h old, skipping (use --force).")
        return "skipped"

    print(f"{iata}: querying AeroDataBox for '{icao}'...")
    try:
        raw, quota = fetch_airport_fids(icao, RAPIDAPI_KEY)
    except urllib.error.HTTPError as e:
        print(f"{iata}: HTTP Error {e.code}: {e.reason}", file=sys.stderr)
        if e.code == 429:
            print("Rate limit / monthly quota reached - stopping.", file=sys.stderr)
            return "quota"
        return "failed"
    except (OSError, ValueError) as e:
        print(f"{iata}: failed to fetch schedule data: {e}", file=sys.stderr)
        return "failed"

    if os.getenv("DEBUG_RAW") == "1":
        sample = (raw.get("departures") or raw.get("arrivals") or [None])[0]
        print("--- raw first item ---")
        print(json.dumps(sample, indent=2))
        print("--- end raw ---")

    own_codes = {icao, iata}
    departures = parse_schedule_items(raw.get("departures"), "departure", iata, own_codes)
    arrivals = parse_schedule_items(raw.get("arrivals"), "arrival", iata, own_codes)
    schedules = sorted(departures + arrivals, key=lambda s: s["scheduled_utc"] or "")

    snapshot = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "airport": icao,
        "iata": iata,
        "total_departures": len(departures),
        "total_arrivals": len(arrivals),
        "quota": quota,
        "schedules": schedules,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, separators=(",", ":"), ensure_ascii=False)

    print(f"{iata}: saved {len(schedules)} entries ({len(departures)} dep / {len(arrivals)} arr) to '{path}'")
    if quota:
        print(f"{iata}: quota headers: {quota}")
    print_table(schedules)
    return "ok"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("airports", nargs="*", help="IATA/ICAO/local name; default = flagged in airports.json")
    parser.add_argument("--force", action="store_true", help="fetch even if the file is recent")
    args = parser.parse_args()

    if not RAPIDAPI_KEY:
        # AeroDataBox has no anonymous mode, so skip instead of failing.
        print("No AeroDataBox key found - skipping schedules (no anonymous access exists).")
        if KEY_SEARCHED:
            print("Looked for aerodata.json in:", file=sys.stderr)
            for p in KEY_SEARCHED:
                print(f"  {p}", file=sys.stderr)
        print("Or set the RAPIDAPI_KEY environment variable.", file=sys.stderr)
        print(f"Keeping any existing files in '{OUT_DIR}'.")
        return 0

    registry = load_registry()
    targets = resolve_targets(registry, args.airports)
    if not targets:
        print("Nothing to fetch.", file=sys.stderr)
        return 1

    print(f"Airports: {', '.join(t.get('iata') or t['icao'] for t in targets)}")
    results = []
    for i, ap in enumerate(targets):
        if i > 0 and results and results[-1] == "ok":
            time.sleep(CALL_DELAY_SEC)
        status = fetch_one(ap, args.force)
        results.append(status)
        print()
        if status == "quota":
            break

    ok = results.count("ok")
    print(f"Done: {ok} fetched, {results.count('skipped')} skipped, {results.count('failed')} failed.")
    return 1 if "failed" in results or "quota" in results else 0


if __name__ == "__main__":
    sys.exit(main())