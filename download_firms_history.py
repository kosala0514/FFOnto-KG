#!/usr/bin/env python3
"""Download NASA FIRMS hotspots around site S for other years as CSV.

Used to check the fire record. Fetches July of each year by default (UTC
dates, square box around site S). Needs a FIRMS MAP_KEY. Standard library.

    export FIRMS_MAP_KEY=your_key
    python3 download_firms_history.py
    python3 download_firms_history.py --years 2020 2025 --months 6 7 8 9
"""

import argparse
import calendar
import csv
import io
import math
import os
import sys
import urllib.request
from datetime import date, timedelta
from pathlib import Path

API = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
SITE = (39.72982, -120.12423)  # lat, lon
SOURCES = ["VIIRS_SNPP_SP", "VIIRS_NOAA20_SP", "VIIRS_NOAA21_SP", "MODIS_SP"]


def fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            return resp.read().decode("utf-8-sig")
    except OSError as exc:  # the URL holds the key, so it is not printed
        sys.exit(f"Request failed: {exc}. Rerun to resume.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--years", nargs=2, type=int, default=[2016, 2025],
                        metavar=("FIRST", "LAST"))
    parser.add_argument("--months", nargs="+", type=int, default=[7])
    parser.add_argument("--radius-km", type=float, default=20)
    parser.add_argument("--sources", nargs="+", default=SOURCES)
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/firms_history"))
    args = parser.parse_args()
    key = os.environ.get("FIRMS_MAP_KEY") or sys.exit("Set FIRMS_MAP_KEY.")
    args.out.mkdir(parents=True, exist_ok=True)

    lat, lon = SITE
    dlat = args.radius_km / 110.95
    dlon = args.radius_km / (111.32 * math.cos(math.radians(lat)))
    bbox = f"{lon - dlon:.4f},{lat - dlat:.4f},{lon + dlon:.4f},{lat + dlat:.4f}"

    for year in range(args.years[0], args.years[1] + 1):
        for month in args.months:
            for source in args.sources:
                path = args.out / f"{source}_site_{year}-{month:02d}.csv"
                if path.exists():
                    continue
                day = date(year, month, 1)
                last = date(year, month, calendar.monthrange(year, month)[1])
                header, rows = None, []
                while day <= last:
                    days = min(5, (last - day).days + 1)  # API limit
                    text = fetch(f"{API}/{key}/{source}/{bbox}/{days}/{day}")
                    if not text.startswith("latitude"):
                        sys.exit(f"FIRMS error {source} {day}: {text.strip()[:200]}")
                    reader = csv.DictReader(io.StringIO(text))
                    header = reader.fieldnames
                    rows += reader
                    day += timedelta(days=days)
                tmp = path.with_suffix(".tmp")
                with tmp.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=header)
                    writer.writeheader()
                    writer.writerows(rows)
                tmp.replace(path)
                print(f"{path.name}: {len(rows)} hotspots")


if __name__ == "__main__":
    main()
