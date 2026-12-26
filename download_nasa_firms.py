#!/usr/bin/env python3
"""Download California satellite fire hotspots from the NASA FIRMS archive as CSV.

Needs a free MAP_KEY: https://firms.modaps.eosdis.nasa.gov/api/map_key/
Uses only the Python standard library.

    export FIRMS_MAP_KEY=your_key
    python3 download_nasa_firms.py                 # July 2026, Pacific time
    python3 download_nasa_firms.py --utc           # July 2026, UTC
"""

import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://firms.modaps.eosdis.nasa.gov/api"
BOUNDARY_URL = ("https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/"
                "State_County/MapServer/0/query?" + urllib.parse.urlencode(
                    {"where": "STATE='06'", "outFields": "NAME",
                     "outSR": 4326, "f": "geojson"}))

# Standard Processing (archive quality) products.
SOURCES = ["VIIRS_SNPP_SP", "VIIRS_NOAA20_SP", "VIIRS_NOAA21_SP", "MODIS_SP"]
MAX_DAYS = 5  # per request, set by the API


def fetch(url, retries=4):
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                return resp.read().decode("utf-8-sig")
        except OSError as exc:
            # The URL holds the MAP_KEY, so it is deliberately not printed.
            if attempt == retries:
                sys.exit(f"Request failed: {exc}. Check your MAP_KEY and connection.")
            print(f"  attempt {attempt} failed ({exc}); retrying", file=sys.stderr)
            time.sleep(2 ** attempt)


def load_rings(path):
    """Return the boundary's rings, each with its bounding box."""
    if not path.exists():
        text = fetch(BOUNDARY_URL)
        if not json.loads(text).get("features"):
            sys.exit("Could not download the California boundary.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    data = json.loads(path.read_text(encoding="utf-8"))
    rings = []
    for feature in data.get("features", [data]):
        geom = feature.get("geometry", feature)
        polygons = geom["coordinates"]
        if geom["type"] == "Polygon":
            polygons = [polygons]
        for polygon in polygons:
            for ring in polygon:
                xs, ys = [p[0] for p in ring], [p[1] for p in ring]
                rings.append((min(xs), min(ys), max(xs), max(ys), ring))
    return rings


def inside(lon, lat, rings):
    """Even-odd ray casting; handles multipolygons and holes."""
    result = False
    for west, south, east, north, ring in rings:
        if not (west <= lon <= east and south <= lat <= north):
            continue
        for a, b in zip(ring, ring[1:]):
            if (a[1] > lat) != (b[1] > lat):
                if lon < a[0] + (lat - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                    result = not result
    return result


def acquired(row):
    """Acquisition time of a hotspot as an aware UTC datetime."""
    stamp = f"{row['acq_date']} {row['acq_time'].zfill(4)}"
    return datetime.strptime(stamp, "%Y-%m-%d %H%M").replace(tzinfo=timezone.utc)


def check_availability(key, sources, first, last):
    """Warn if the archive does not yet cover the requested dates."""
    text = fetch(f"{API}/data_availability/csv/{key}/ALL")
    if not text.startswith("data_id"):
        sys.exit(f"FIRMS error: {text.strip()[:200]}")
    ranges = {r["data_id"]: r for r in csv.DictReader(io.StringIO(text))}
    for source in sources:
        r = ranges.get(source)
        if (not r or r["min_date"] > first.isoformat()
                or r["max_date"] < last.isoformat()):
            have = f"{r['min_date']} to {r['max_date']}" if r else "nothing"
            print(f"WARNING: {source} has {have}; results may be incomplete. "
                  f"Consider {source.replace('_SP', '_NRT')}.", file=sys.stderr)


def download_source(key, source, bbox, first, last):
    header, rows = None, []
    day = first
    while day <= last:
        days = min(MAX_DAYS, (last - day).days + 1)
        text = fetch(f"{API}/area/csv/{key}/{source}/{bbox}/{days}/{day}")
        # Errors such as a bad key come back as plain text instead of CSV.
        if not text.startswith("latitude"):
            sys.exit(f"FIRMS error for {source} {day}: {text.strip()[:200]}")
        reader = csv.DictReader(io.StringIO(text))
        header = reader.fieldnames
        rows.extend(reader)
        day += timedelta(days=days)
    return header, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--key", default=os.environ.get("FIRMS_MAP_KEY"),
                        help="MAP_KEY (default: $FIRMS_MAP_KEY)")
    parser.add_argument("--sources", nargs="+", default=SOURCES,
                        help="default: %(default)s")
    parser.add_argument("--utc", action="store_true",
                        help="use the UTC month instead of Pacific time")
    parser.add_argument("--out", type=Path, help="output folder "
                        "(default: california_wildfire_YYYY_MM/nasa_firms)")
    parser.add_argument("--boundary", type=Path, help="California GeoJSON; "
                        "downloaded from the US Census if missing")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing output files")
    args = parser.parse_args()
    if not args.key:
        sys.exit("No MAP_KEY. Set FIRMS_MAP_KEY or pass --key.\n"
                 "Get one at https://firms.modaps.eosdis.nasa.gov/api/map_key/")

    base = Path(f"california_wildfire_{args.month.replace('-', '_')}")
    out = args.out or base / "nasa_firms"
    paths = {s: out / f"{s}_ca_{args.month}.csv" for s in args.sources}
    existing = [str(p) for p in paths.values() if p.exists()]
    if existing and not args.overwrite:
        sys.exit("Already exists (use --overwrite or --out):\n  " + "\n  ".join(existing))

    tz = timezone.utc if args.utc else ZoneInfo("America/Los_Angeles")
    start = datetime.strptime(args.month, "%Y-%m").replace(tzinfo=tz)
    end = start.replace(year=start.year + start.month // 12,
                        month=start.month % 12 + 1)
    # API dates are UTC, so a Pacific month spills into the following day.
    first = start.astimezone(timezone.utc).date()
    last = (end - timedelta(seconds=1)).astimezone(timezone.utc).date()

    rings = load_rings(args.boundary or base / "boundary" / "california.geojson")
    bbox = ",".join(str(round(f(r[i] for r in rings), 4))
                    for i, f in enumerate((min, min, max, max)))

    check_availability(args.key, args.sources, first, last)
    out.mkdir(parents=True, exist_ok=True)

    for source, path in paths.items():
        print(f"Downloading {source}...")
        header, rows = download_source(args.key, source, bbox, first, last)
        # The bounding box includes parts of neighbouring states, so clip.
        kept = [r for r in rows
                if start <= acquired(r) < end
                and inside(float(r["longitude"]), float(r["latitude"]), rings)]
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=header)
            writer.writeheader()
            writer.writerows(kept)
        tmp.replace(path)
        print(f"  saved {len(kept)} of {len(rows)} hotspots to {path}")


if __name__ == "__main__":
    main()
