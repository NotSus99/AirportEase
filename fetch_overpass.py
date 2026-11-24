import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request

# Create SSL context with unverified fallback for Windows certificate issues
try:
    import certifi

    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except (ImportError, Exception):
    SSL_CONTEXT = ssl._create_unverified_context()

# Public Overpass API mirror endpoints
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.nchc.org.tw/api/interpreter",
]

STATUS_URL = "https://overpass-api.de/api/status"


def get_slot_wait_time() -> int:
    """Check Overpass API status and return required wait time in seconds."""
    req = urllib.request.Request(STATUS_URL)
    req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")

    try:
        with urllib.request.urlopen(
            req, context=SSL_CONTEXT, timeout=10
        ) as resp:
            text = resp.read().decode("utf-8")

        # Parse text for lines like: "Slot available after: ..., in 12 seconds."
        match = re.search(r"in (\d+)\s+seconds", text)
        if match:
            return int(match.group(1))

        # Check if slots are currently available
        if "available now" in text or "0 slots available" not in text:
            return 0
    except Exception as e:
        print(
            f"Warning: Could not fetch status page ({e}). Defaulting wait to 0s.",
            file=sys.stderr,
        )

    return 0


def fetch_airport_services(bbox: dict) -> dict:
    """Fetch gates, terminals, shops, lounges, and amenities within a bounding box."""
    # Check status and wait if slots are cooling down
    wait_time = get_slot_wait_time()
    if wait_time > 0:
        print(f"Overpass slot busy. Pausing for {wait_time}s before running query...")
        time.sleep(wait_time + 1)  # Buffer by 1 second

    bbox_str = f"{bbox['lamin']},{bbox['lomin']},{bbox['lamax']},{bbox['lomax']}"

    # Overpass QL query targeting gates, terminals, shops, amenities, and lounges
    query = f"""
    [out:json][timeout:40];
     (
      // Standard Lounges & Gates
      node["aeroway"="gate"]({bbox_str});
      node["aeroway"="lounge"]({bbox_str});
      way["aeroway"="lounge"]({bbox_str});
      relation["aeroway"="lounge"]({bbox_str});
      
      // Amenity Lounges
      node["amenity"="lounge"]({bbox_str});
      way["amenity"="lounge"]({bbox_str});
      relation["amenity"="lounge"]({bbox_str});

      // Catch Lounges Mapped by Name (e.g., "SilverKris Lounge", "Plaza Premium")
      node["name"~"[Ll]ounge"]({bbox_str});
      way["name"~"[Ll]ounge"]({bbox_str});

      // Other Amenities & Terminals
      node["amenity"]({bbox_str});
      node["shop"]({bbox_str});
      way["aeroway"="terminal"]({bbox_str});
    );
    out body center;
    """

    data = urllib.parse.urlencode({"data": query}).encode("utf-8")

    for url in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("User-Agent", "Python-Airport-Fetcher/1.0")
            print(f"Querying Overpass server: {url}...")

            with urllib.request.urlopen(
                req, context=SSL_CONTEXT, timeout=35
            ) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                print(
                    "Received HTTP 429 (Rate Limit). Retrying in 10s...",
                    file=sys.stderr,
                )
                time.sleep(10)
            else:
                print(
                    f"Warning: {url} HTTP Error {e.code}. Trying next mirror...",
                    file=sys.stderr,
                )
        except (urllib.error.URLError, TimeoutError) as e:
            print(
                f"Warning: {url} failed or timed out ({e}). Trying next mirror...",
                file=sys.stderr,
            )

    raise TimeoutError("All Overpass API endpoints failed or timed out.")


def parse_services(raw_data: dict) -> list:
    """Extract and format clean airport elements."""
    results = []
    for element in raw_data.get("elements", []):
        tags = element.get("tags", {})
        name = tags.get("name") or tags.get("ref") or "Unnamed Feature"
        amenity = tags.get("amenity")
        aeroway = tags.get("aeroway")
        shop = tags.get("shop")

        # Explicit check: If category is lounge OR name contains 'lounge'
        if amenity == "lounge" or aeroway == "lounge" or "lounge" in name.lower():
            category = "lounge"
        elif aeroway == "gate":
            category = "gate"
        elif shop:
            category = f"shop:{shop}"
        elif amenity:
            category = amenity
        else:
            category = "other"

        opening_hours = tags.get("opening_hours")
        lat = element.get("lat") or element.get("center", {}).get("lat")
        lon = element.get("lon") or element.get("center", {}).get("lon")

        if lat and lon:
            results.append(
                {
                    "id": element.get("id"),
                    "name": name,
                    "category": category,
                    "opening_hours": opening_hours,
                    "lat": round(lat, 4),
                    "lon": round(lon, 4),
                }
            )
    return results


def save_to_json(data: list, output_filepath: str) -> None:
    """Save parsed data payload into a formatted JSON file."""
    os.makedirs(os.path.dirname(output_filepath) or ".", exist_ok=True)

    payload = {
        "total_count": len(data),
        "services": data,
    }

    with open(output_filepath, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    print(f"Successfully saved {len(data)} items to '{output_filepath}'")


if __name__ == "__main__":
    LGK_BBOX = {
       "lamin": "6.3200",   # South
        "lomin": "99.7150",  # West
        "lamax": "6.3550",   # North
        "lomax": "99.7450",  # East
    }   

    OUTPUT_PATH = "data/airport_services.json"  

    print("Fetching airport layout and services...")
    try:
        raw_response = fetch_airport_services(LGK_BBOX)
        parsed_items = parse_services(raw_response)
        save_to_json(parsed_items, OUTPUT_PATH)
    except Exception as err:
        print(f"Execution failed: {err}", file=sys.stderr)
        sys.exit(1)