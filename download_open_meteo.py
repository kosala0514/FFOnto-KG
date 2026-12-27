#!/usr/bin/env python3
"""Download Open-Meteo hourly temperature, humidity, wind and rain as JSON.

Open-Meteo answers for points, so this samples a regular grid over California
(default 0.25 degrees) plus site S. Times are UTC. These are modelled values,
not station observations. The free API is for non-commercial use and is rate
limited. Needs the California boundary written by download_nasa_firms.py.
Standard library only; rerunning resumes.

    python3 download_open_meteo.py
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

API = "https://archive-api.open-meteo.com/v1/archive"
VARIABLES = ("temperature_2m,relative_humidity_2m,wind_speed_10m,"
             "wind_direction_10m,wind_gusts_10m,precipitation")
SITE = (39.72982, -120.12423)  # lat, lon
BATCH = 50


def inside(lon, lat, polygons):
    result = False
    for polygon in polygons:
        for ring in polygon:
            for a, b in zip(ring, ring[1:]):
                if (a[1] > lat) != (b[1] > lat):
                    if lon < a[0] + (lat - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                        result = not result
    return result


def grid_points(boundary, step):
    data = json.loads(boundary.read_text(encoding="utf-8"))
    polygons = []
    for feature in data["features"]:
        geom = feature["geometry"]
        polygons += ([geom["coordinates"]] if geom["type"] == "Polygon"
                     else geom["coordinates"])
    points = [SITE]
    for i in range(int((42.01 - 32.53) / step) + 1):
        for j in range(int((124.48 - 114.13) / step) + 1):
            lat, lon = round(32.53 + i * step, 4), round(-124.48 + j * step, 4)
            if inside(lon, lat, polygons):
                points.append((lat, lon))
    return points


def fetch(url, retries=5):
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, timeout=180) as resp:
                return json.load(resp)
        except OSError as exc:
            if attempt == retries:
                sys.exit(f"Request failed: {exc}. Rerun later to resume.")
            limited = isinstance(exc, urllib.error.HTTPError) and exc.code == 429
            time.sleep(65 if limited else 2 ** attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--step", type=float, default=0.25, help="grid spacing, degrees")
    parser.add_argument("--boundary", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    base = Path(f"california_wildfire_{args.month.replace('-', '_')}")
    boundary = args.boundary or base / "boundary" / "california.geojson"
    if not boundary.exists():
        sys.exit(f"Missing {boundary}; run download_nasa_firms.py first.")
    out = args.out or base / "open_meteo"
    out.mkdir(parents=True, exist_ok=True)

    start = datetime.strptime(args.month, "%Y-%m")
    end = (start + timedelta(days=32)).replace(day=1)  # covers the Pacific month
    points = grid_points(boundary, args.step)

    for i in range(0, len(points), BATCH):
        path = out / f"open_meteo_{args.month}_step{args.step}_{i // BATCH:03d}.json"
        if path.exists():
            continue
        batch = points[i:i + BATCH]
        data = fetch(f"{API}?" + urllib.parse.urlencode({
            "latitude": ",".join(str(p[0]) for p in batch),
            "longitude": ",".join(str(p[1]) for p in batch),
            "start_date": f"{start:%F}", "end_date": f"{end:%F}",
            "hourly": VARIABLES, "wind_speed_unit": "ms", "timezone": "UTC",
        }))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
        print(f"saved {min(i + BATCH, len(points))}/{len(points)} points")
        time.sleep(10)


if __name__ == "__main__":
    main()
