#!/usr/bin/env python3
"""Download HRRR hourly 10 m wind (U, V) and surface gust as GRIB2, 3 km.

Reads NOAA's public S3 archive and fetches only the three wanted messages of
each analysis file by byte range. The grids cover the whole CONUS (clip to
California afterwards); expect several GB for a month. Wind speed and direction
are derived from U and V, which are relative to the model grid, not true north.
Standard library only; rerunning resumes.

    python3 download_hrrr.py                    # July 2026, Pacific time
"""

import argparse
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
WANTED = (":UGRD:10 m above ground:", ":VGRD:10 m above ground:", ":GUST:surface:")


def fetch(url, byte_range=None, retries=4):
    request = urllib.request.Request(url)
    if byte_range:
        request.add_header("Range", f"bytes={byte_range}")
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=120) as resp:
                if byte_range and resp.status != 206:
                    raise OSError("server ignored the byte range")
                return resp.read()
        except OSError:
            if attempt == retries:
                raise
            time.sleep(2 ** attempt)


def download_hour(when, out):
    path = out / f"hrrr_{when:%Y%m%d_%H}z_wind.grib2"
    if path.exists():
        return None
    url = f"{BASE}/hrrr.{when:%Y%m%d}/conus/hrrr.t{when:%H}z.wrfsfcf00.grib2"
    try:
        lines = fetch(url + ".idx").decode().splitlines()
        starts = [int(line.split(":")[1]) for line in lines]
        parts = []
        for i, line in enumerate(lines):
            if any(w in line for w in WANTED):
                end = starts[i + 1] - 1 if i + 1 < len(starts) else ""
                parts.append(fetch(url, f"{starts[i]}-{end}"))
        if len(parts) != len(WANTED):
            return f"{when:%F %H}z: found {len(parts)} of {len(WANTED)} fields"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(b"".join(parts))
        tmp.replace(path)
    except OSError as exc:
        return f"{when:%F %H}z: {exc}"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    start = datetime.strptime(args.month, "%Y-%m").replace(
        tzinfo=ZoneInfo("America/Los_Angeles"))
    end = (start + timedelta(days=32)).replace(day=1)
    when, hours = start.astimezone(timezone.utc), []
    while when < end:
        hours.append(when)
        when += timedelta(hours=1)

    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "hrrr"
    out.mkdir(parents=True, exist_ok=True)
    failed = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for n, error in enumerate(pool.map(lambda h: download_hour(h, out), hours), 1):
            if error:
                failed.append(error)
            if n % 24 == 0 or n == len(hours):
                print(f"{n}/{len(hours)} hours")
    if failed:
        sys.exit("Failed (rerun to retry):\n  " + "\n  ".join(failed))


if __name__ == "__main__":
    main()
