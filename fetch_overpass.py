"""Fetch airport amenities (gates, terminals, lounges, dining, shops...) from
OpenStreetMap via Overpass, one file per airport: data/airports/<IATA>.json
(or the airport's own 'file' path from airports.json)

Airports come from airports.json (the same file the website reads), so an airport
is always identified by its IATA/ICAO code, whatever it is called locally
(KUL = KLIA, SIN = Changi).

Usage:
    python fetch_overpass.py                 every airport in airports.json
                                             (skips files fetched in the last 7 days)
    python fetch_overpass.py KUL SIN         only these (IATA, ICAO or local name)
    python fetch_overpass.py --force KUL     refetch even if the file is recent

Amenities rarely change, so run this once and then only occasionally.

Environment overrides: AIRPORTS_PATH, AIRPORTS_OUT_DIR, ALLOW_INSECURE_SSL=1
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

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.nchc.org.tw/api/interpreter",
]
STATUS_URL = "https://overpass-api.de/api/status"

REGISTRY_PATH = os.getenv("AIRPORTS_PATH", "data/airports.json")
OUT_DIR = os.getenv("AIRPORTS_OUT_DIR", "data/airports")
MAX_AGE_DAYS = 7
PAUSE_BETWEEN_AIRPORTS_SEC = 5

# Named amenities that are just street furniture, not useful on a flight page.
SKIP_AMENITIES = {"bench", "waste_basket", "bicycle_parking", "parking_space"}


# ---------- registry ----------
def norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def load_registry() -> list:
    with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else data.get("airports", [])


def find_airport(registry: list, code: str):
    key = norm(code)
    for ap in registry:
        names = [ap.get("iata"), ap.get("icao")] + list(ap.get("aliases") or [])
        if key in {norm(n) for n in names if n}:
            return ap
    return None


# ---------- Overpass ----------
def get_slot_wait_time() -> int:
    """Check Overpass API status and return required wait time in seconds."""
    req = urllib.request.Request(STATUS_URL)
    req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=10) as resp:
            text = resp.read().decode("utf-8")
        match = re.search(r"in (\d+)\s+seconds", text)
        if match:
            return int(match.group(1))
    except Exception as e:
        print(f"Warning: could not fetch status page ({e}). Assuming no wait.", file=sys.stderr)
    return 0


def build_query(ap: dict) -> str:
    around = f"(around:{int(ap.get('radius', 3000))},{ap['lat']},{ap['lon']})"
    return f"""
[out:json][timeout:60];
(
  nwr["aeroway"~"^(gate|lounge|terminal)$"]{around};
  nwr["amenity"]["name"]{around};
  nwr["shop"]["name"]{around};
  nwr["name"~"[Ll]ounge"]{around};
);
out body center;
"""


def run_query(query: str) -> dict:
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    for url in OVERPASS_ENDPOINTS:
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url, data=data, method="POST")
                req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")
                print(f"  Querying {url} ...")
                with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=90) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as e:
                if e.code in (429, 504) and attempt == 1:
                    print(f"  HTTP {e.code}, retrying this server in 10s...", file=sys.stderr)
                    time.sleep(10)
                    continue
                print(f"  Warning: {url} HTTP {e.code}. Trying next mirror...", file=sys.stderr)
                break
            except (OSError, ValueError) as e:
                print(f"  Warning: {url} failed ({e}). Trying next mirror...", file=sys.stderr)
                break
    raise RuntimeError("All Overpass endpoints failed or timed out.")


# ---------- parsing ----------
def categorize(tags: dict, name: str) -> str:
    amenity, aeroway, shop = tags.get("amenity"), tags.get("aeroway"), tags.get("shop")
    if amenity == "lounge" or aeroway == "lounge" or "lounge" in name.lower():
        return "lounge"
    if aeroway == "gate":
        return "gate"
    if aeroway == "terminal":
        return "terminal"
    if shop:
        return f"shop:{shop}"
    if amenity:
        return amenity
    return "other"


def parse_services(raw: dict) -> list:
    """Extract clean, de-duplicated airport elements."""
    results, seen = [], set()
    for el in raw.get("elements", []):
        tags = el.get("tags") or {}
        if tags.get("amenity") in SKIP_AMENITIES:
            continue

        lat = el.get("lat", (el.get("center") or {}).get("lat"))
        lon = el.get("lon", (el.get("center") or {}).get("lon"))
        if lat is None or lon is None:
            continue

        aeroway = tags.get("aeroway")
        name = tags.get("name")
        if not name and aeroway == "gate" and tags.get("ref"):
            name = f"Gate {tags['ref']}"
        if not name:
            continue  # unnamed features are not useful to show

        category = categorize(tags, name)
        key = (name.lower(), category, round(lat, 3), round(lon, 3))
        if key in seen:
            continue
        seen.add(key)

        item = {
            "id": f"{(el.get('type') or 'x')[0]}{el.get('id')}",  # n123 / w456 / r789
            "name": name,
            "category": category,
            "opening_hours": tags.get("opening_hours"),
            "lat": round(lat, 4),
            "lon": round(lon, 4),
        }
        if tags.get("level"):
            item["level"] = tags["level"]
        results.append(item)

    results.sort(key=lambda r: (r["category"], r["name"].lower()))
    return results


# ---------- main ----------
def is_fresh(path: str) -> bool:
    if not os.path.exists(path):
        return False
    return (time.time() - os.path.getmtime(path)) / 86400 < MAX_AGE_DAYS


def fetch_one(ap: dict, force: bool) -> bool:
    iata = ap["iata"]
    path = ap.get("file") or os.path.join(OUT_DIR, f"{iata}.json")
    if is_fresh(path) and not force:
        print(f"{iata}: file is less than {MAX_AGE_DAYS} days old, skipping (use --force).")
        return True

    print(f"{iata}: fetching amenities for {ap.get('name', iata)}...")
    wait = get_slot_wait_time()
    if wait > 0:
        print(f"  Overpass slot busy, waiting {wait}s...")
        time.sleep(wait + 1)

    try:
        raw = run_query(build_query(ap))
    except RuntimeError as e:
        print(f"{iata}: {e}", file=sys.stderr)
        return False

    services = parse_services(raw)
    payload = {
        "iata": iata,
        "icao": ap.get("icao"),
        "name": ap.get("name"),
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_count": len(services),
        "services": services,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
    print(f"{iata}: saved {len(services)} items to '{path}'")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("airports", nargs="*", help="IATA/ICAO/local name; default = all in airports.json")
    parser.add_argument("--force", action="store_true", help="refetch even if the file is recent")
    args = parser.parse_args()

    try:
        registry = load_registry()
    except Exception as e:
        print(f"Could not read '{REGISTRY_PATH}': {e}", file=sys.stderr)
        return 1

    if args.airports:
        targets = []
        for code in args.airports:
            ap = find_airport(registry, code)
            if ap:
                targets.append(ap)
            else:
                print(f"'{code}' is not in {REGISTRY_PATH}; add it there first.", file=sys.stderr)
    else:
        targets = registry

    ok = True
    for i, ap in enumerate(targets):
        if i > 0:
            time.sleep(PAUSE_BETWEEN_AIRPORTS_SEC)
        ok = fetch_one(ap, args.force) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
