# AirportEase

A lightweight flight and airport information page for travellers, built as a **static website with no server**. Search by route or flight number, see a departures and arrivals board, follow a flight on a single-route map, and check the weather and the shops, lounges and facilities at the airport, all on one screen.

**Live demo:** [your-username.github.io/your-repo](https://your-username.github.io/your-repo)

> Built as a university capstone project. Author: SY.

## Features

- **Route search.** Pick an origin and a destination and see the scheduled flights between them, with times, delay, status and departure gate.
- **Flight number search.** Choose an airline from the list, or type its IATA (for example `3U`) or ICAO (for example `CSC`) code, then enter the number.
- **Board.** Departures or arrivals of an airport with a "Now" divider, delay and cancellation markers, and filters for flight number, airline and delayed flights.
- **Flight progress.** Terminal, gate and baggage belt for each end, with an elapsed and remaining bar.
- **Single-route map.** A route line with the aircraft shown as a live arrow when OpenSky has seen it recently, or as a dashed circle marked as an estimate otherwise.
- **Weather.** Current conditions and a 12-hour forecast for the departure and arrival airports.
- **Terminal directory.** Gates, lounges, dining, shops and services for each airport, with a text filter.
- **Honest data labelling.** The page shows how old each data source is, and positions derived from schedule times are labelled as estimates.
- **Responsive.** Works from phone to desktop. The page reloads its data every five minutes while the tab is open.

## How it works

There is no backend. Scheduled Python scripts fetch data and write JSON files, and GitHub Pages serves those files together with the web page. Visitors never call the rate-limited APIs.

### Matching and status logic

- **Flight identifiers.** Schedules use IATA flight numbers (`MH 366`) while OpenSky uses ICAO callsigns (`MAS366`). The scripts build the callsign from the airline's ICAO code and the flight digits, and the page matches both forms.
- **Merging.** A departure entry from one airport and the arrival entry of the same flight at the other airport are merged into one flight record. When only one side exists (for example the flight left before the departure airport's schedule window), the missing time is estimated.
- **Estimated progress.** The missing end uses the median duration of the same route's flights where both ends are known, or a distance-based estimate (great-circle distance at 780 km/h plus 30 minutes) when none are. Positions on the map are interpolated along the great-circle route from that progress.
- **Live versus estimated.** A flight is drawn as live only if OpenSky saw its callsign in a snapshot taken within the last 45 minutes (the snapshot's `updated` time, not the aircraft's own observation time) and the aircraft is not on the ground.
- **Delay and status.** The status chip is derived from the schedule times and the clock. A delay is shown only when the provider reports a revised time.

## Project structure

```
.
├── index.html                  # the whole web app (HTML, CSS, JavaScript; no framework, no build step)
├── index.css                  # design tokens (colours, type, spacing) from the Figma design
├── airports.json               # airport registry: codes, local names, coordinates, data files
├── fetch_opensky.py            # live aircraft snapshot -> data/flights.json
├── fetch_schedules.py          # schedules per airport -> data/schedules/<IATA>.json
├── fetch_overpass.py           # amenities per airport -> data/airports/<IATA>.json
├── fetch_routes.py             # optional route lookup by callsign (not used by the workflows)
├── data/
│   ├── flights.json            # latest OpenSky snapshot
│   ├── schedules/              # one file per airport
│   └── airports/               # amenities (or custom paths set in airports.json)

**Requirements:** Python 3.10 or newer and a browser. The scripts use only the Python standard library.

**Certificate errors on Windows?** Run `pip install truststore certifi` (the scripts use them when present). As a last resort for local testing only, set `ALLOW_INSECURE_SSL=1`.

### Configuration

**`airports.json`** is the registry that ties every code and local name to one airport:

```json
{
  "iata": "KUL",
  "icao": "WMKK",
  "name": "Kuala Lumpur International Airport (KLIA)",
  "aliases": ["KLIA", "KLIA2"],
  "lat": 2.7456,
  "lon": 101.7099,
  "radius": 3500,
  "schedules": true,
  "file": "data/KLIA_airport_services.json"
}
```

`radius` is the amenity search radius in metres. `schedules: true` includes the airport in `fetch_schedules.py` runs, and the optional `file` points to an existing amenities file. To add an airport, add an entry, run the fetch scripts, and commit the new files. Coordinates are needed for the map and the weather.

**Environment variables** (all optional):

| Script | Variable | Default |
|---|---|---|
| `fetch_opensky.py` | `LAMIN`, `LOMIN`, `LAMAX`, `LOMAX` | `-11`, `92`, `28`, `128` (South-East Asia and Hong Kong) |
| `fetch_opensky.py` | `OUTPUT_PATH`, `CREDENTIALS_PATH` | `data/flights.json`, `credentials.json` |
| `fetch_schedules.py` | `MIN_AGE_HOURS` | `20` (skip airports fetched more recently; use `--force` to override) |
| `fetch_schedules.py` | `SCHEDULES_OUT_DIR`, `AIRPORTS_PATH` | `data/schedules`, `airports.json` |
| `fetch_overpass.py` | `AIRPORTS_OUT_DIR`, `AIRPORTS_PATH` | `data/airports`, `airports.json` |
| all | `ALLOW_INSECURE_SSL` | unset |

## API usage and limits

| Service | Cost | Planned use |
|---|---|---|
| AeroDataBox | 2 units per airport call on the plan used (the quota headers showed 400 units per month) | 2 airports twice a day is about 8 units a day |
| OpenSky | Credits depend on the size of the query box (about 4 per call for a South-East Asia box, by OpenSky's area-based rule) | 48 calls a day is about 192 credits |
| Open-Meteo | Free, no key, called by the browser | 2 requests per selected flight, cached for 10 minutes |
| Overpass | Free, fair use | One query per airport, refreshed at most weekly |

Check your own account's allowance in the response headers (`x-ratelimit-api-units-remaining` for AeroDataBox, `X-Rate-Limit-Remaining` for OpenSky). Each schedule file also stores the quota headers it received.

## Security

- API keys are read from environment variables or from `credentials.json` and `aerodata.json`. **Never commit those two files.** Make sure `.gitignore` lists them (and `.venv/`), and use GitHub secrets for the workflows.
- If a key was ever committed, replace it. Deleting the file does not remove it from Git history.
- The browser never sees a key: the only requests it makes itself go to Open-Meteo and the map tile server, which need none.

## Performance measurement

Open the page with `?perf=1` at the end of the address (for example `http://localhost:8000/?perf=1`), use route search, flight search, flight selection and the board about 10 times each, then run `perfReport()` in the browser console. It prints the number of runs and the mean and maximum render time (in milliseconds) for each action, measured from the moment the data is available until the browser has painted the result.

## Known limitations

- **Data age.** Live positions are a snapshot published every 30 minutes (plus scheduler delay). Schedules cover roughly 2.5 hours before to 10 hours after each fetch, and statuses such as *Expected* describe the moment of that fetch.
- **Coverage.** OpenSky depends on volunteer receivers, so some flights, especially over the sea, are not seen. Automated schedules cover only KUL and SIN, so a route between two other airports cannot be listed. Other airports can be fetched by hand.
- **Estimated positions.** Estimates assume a great-circle path and even progress, and the duration rule has not been validated against ground truth. They are always labelled as estimates.
- **Belts and amenities.** Baggage belts are often not assigned yet at fetch time (15% of arrivals had one in a sample of 401), and OpenStreetMap amenity data depends on volunteer tagging.
- **Delay display.** A delay is flagged only when the provider gives a revised time, so some flights marked *Delayed* in the feed are not highlighted.
- **Time zones.** Times are shown in the viewer's time zone, not the airport's.
- **Third-party terms.** Republishing provider data on a public site is subject to each provider's terms. Check them before making the site public.

## Roadmap

- Wider airport coverage within the free quotas, or a paid plan.
- A small cached serverless function to refresh one selected flight on demand.
- Validate and improve the position estimates against OpenSky tracks.
- Use the feed's own status values (Delayed, Boarding, Gate closed) when the data is recent.
- Aircraft counts within 50 km of an airport, computed from the existing snapshot.
- Airport-local times, a formal usability study and an accessibility audit.

## Tech stack

HTML, CSS and JavaScript (no framework) · Python 3 standard library · GitHub Actions and GitHub Pages · [Leaflet](https://leafletjs.com) 1.9.4 · fonts Inter and JetBrains Mono · designed in Figma.

## Credits and licence

- Flight state data: [The OpenSky Network](https://opensky-network.org).
- Schedules: [AeroDataBox](https://aerodatabox.com), through RapidAPI.
- Map tiles, amenity data and geometry: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL).
- Weather: [Open-Meteo](https://open-meteo.com).
- Map library: [Leaflet](https://leafletjs.com).
