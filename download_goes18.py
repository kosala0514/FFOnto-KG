#!/usr/bin/env python3
"""Download GOES-18 (West) fire detection and radiative power files (NetCDF).

Product ABI-L2-FDC, 2 km, from NOAA's public S3 bucket. The default sector FDCC
(CONUS/PACUS) is every 5 minutes; FDCF (full disk) is every 10. Files are not
clipped to California. A month of FDCC is about 9,000 files and a few GB.
Standard library only; rerunning resumes.

    python3 download_goes18.py
    python3 download_goes18.py --product ABI-L2-FDCF
"""

import argparse
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://noaa-goes18.s3.amazonaws.com"
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def fetch(url, retries=4):
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                return resp.read()
        except OSError:
            if attempt == retries:
                raise
            time.sleep(2 ** attempt)


def list_hour(product, when):
    """Return (key, size) for the files of one UTC hour."""
    query = urllib.parse.urlencode(
        {"list-type": 2, "prefix": f"{product}/{when:%Y/%j/%H}/"})
    root = ET.fromstring(fetch(f"{BASE}/?{query}"))  # under 1000 keys per hour
    return [(c.findtext(f"{NS}Key"), int(c.findtext(f"{NS}Size")))
            for c in root.findall(f"{NS}Contents")]


def download(item, out):
    key, size = item
    path = out / key.rsplit("/", 1)[1]
    if path.exists() and path.stat().st_size == size:
        return None
    try:
        data = fetch(f"{BASE}/{key}")
        if len(data) != size:
            return f"{path.name}: incomplete"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    except OSError as exc:
        return f"{path.name}: {exc}"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--product", default="ABI-L2-FDCC",
                        choices=["ABI-L2-FDCC", "ABI-L2-FDCF"])
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    start = datetime.strptime(args.month, "%Y-%m").replace(
        tzinfo=ZoneInfo("America/Los_Angeles"))
    end = (start + timedelta(days=32)).replace(day=1)
    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "goes18"
    out.mkdir(parents=True, exist_ok=True)

    when, failed = start.astimezone(timezone.utc), []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        while when < end:
            items = list_hour(args.product, when)
            failed += [e for e in pool.map(lambda i: download(i, out), items) if e]
            print(f"{when:%F %H}z: {len(items)} files")
            when += timedelta(hours=1)
    if failed:
        sys.exit("Failed (rerun to retry):\n  " + "\n  ".join(failed))


if __name__ == "__main__":
    main()
