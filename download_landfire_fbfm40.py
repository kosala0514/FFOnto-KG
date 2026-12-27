#!/usr/bin/env python3
"""Download the LANDFIRE Scott & Burgan 40 fuel model (FBFM40) GeoTIFF, 30 m.

Uses the LANDFIRE Product Service (LFPS), which needs an email address and
limits one request to 50 km2. Larger areas are requested as tiles of at most
7 x 7 km, one zip each; rerunning resumes. The default box covers the Elephant
fire perimeter (event E), which contains site S. For another area A, pass
--bbox. Standard library only.

    export LANDFIRE_EMAIL=you@example.org
    python3 download_landfire_fbfm40.py
    python3 download_landfire_fbfm40.py --bbox -120.17 39.70 -120.09 39.76
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://lfps.usgs.gov/api/job"
BBOX = (-120.23, 39.67, -120.04, 39.77)  # W, S, E, N around event E
TILE_KM = 7.0  # 49 km2, under the LFPS limit


def get_json(url):
    with urllib.request.urlopen(url, timeout=120) as resp:
        return json.load(resp)


def find_zip(value):
    """Return the first .zip link anywhere in the status response."""
    if isinstance(value, str):
        return value if value.startswith("http") and value.endswith(".zip") else None
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return next((z for z in map(find_zip, items) if z), None)


def tiles(west, south, east, north):
    """Split the box into pieces no larger than TILE_KM on each side."""
    width = (east - west) * 111.32 * math.cos(math.radians(south))
    height = (north - south) * 110.95
    nx, ny = math.ceil(width / TILE_KM), math.ceil(height / TILE_KM)
    dx, dy = (east - west) / nx, (north - south) / ny
    return [(west + i * dx, south + j * dy, west + (i + 1) * dx, south + (j + 1) * dy)
            for j in range(ny) for i in range(nx)]


def download(email, layer, bbox, path):
    job = get_json(f"{API}/submit?" + urllib.parse.urlencode({
        "Email": email,
        "Layer_List": layer,
        "Area_of_Interest": " ".join(f"{v:.5f}" for v in bbox),
    }))
    job_id = job.get("jobId") or sys.exit(f"Submit failed: {job}")
    print(f"Job {job_id} submitted")

    deadline = time.time() + 3600
    while True:
        status = get_json(f"{API}/status?" + urllib.parse.urlencode({"JobId": job_id}))
        print(f"  {status.get('status')}")
        if status.get("status") == "Succeeded":
            break
        if status.get("status") in ("Failed", "Canceled") or time.time() > deadline:
            sys.exit(f"Job did not finish: {json.dumps(status, indent=2)}")
        time.sleep(10)

    url = find_zip(status) or sys.exit(f"No zip link in: {json.dumps(status, indent=2)}")
    tmp = path.with_suffix(".tmp")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(path)
    print(f"Saved {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", default=os.environ.get("LANDFIRE_EMAIL"))
    parser.add_argument("--layer", default="LF2025_FBFM40", help="default: %(default)s")
    parser.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"),
                        default=BBOX, help="default: %(default)s")
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/landfire"))
    args = parser.parse_args()
    if not args.email:
        sys.exit("Set LANDFIRE_EMAIL or pass --email (required by LFPS).")
    args.out.mkdir(parents=True, exist_ok=True)

    for bbox in tiles(*args.bbox):
        path = args.out / f"{args.layer}_{bbox[0]:.4f}_{bbox[1]:.4f}.zip"
        if path.exists():
            print(f"{path} exists, skipping")
            continue
        download(args.email, args.layer, bbox, path)


if __name__ == "__main__":
    main()
