#!/usr/bin/env python3
"""Download the OpenStreetMap California extract (PBF) from Geofabrik.

One file holds every layer, including roads, forests and protected areas
(filter it afterwards, e.g. with osmium). Geofabrik has no July 2026 snapshot,
so the default is 260101, the last one before July. Use --snapshot 261001 for
the first one after, or "latest". About 1.3 GB. Standard library only.

    python3 download_osm.py
"""

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

BASE = "https://download.geofabrik.de/north-america/us/california"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--snapshot", default="260101", help="YYMMDD or latest")
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/osm"))
    args = parser.parse_args()

    name = f"california-{args.snapshot}.osm.pbf"
    path = args.out / name
    if path.exists():
        sys.exit(f"Already exists: {path}")
    args.out.mkdir(parents=True, exist_ok=True)

    tmp = path.with_suffix(".tmp")
    digest = hashlib.md5()
    with urllib.request.urlopen(f"{BASE}/{name}", timeout=300) as resp, tmp.open("wb") as fh:
        total = int(resp.headers["Content-Length"])
        done = 0
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            print(f"\r{done / 1e6:.0f} of {total / 1e6:.0f} MB", end="", flush=True)
        print()
    if tmp.stat().st_size != total:
        sys.exit("Download incomplete; run again.")
    with urllib.request.urlopen(f"{BASE}/{name}.md5", timeout=120) as resp:
        if resp.read().split()[0].decode() != digest.hexdigest():
            sys.exit("Checksum mismatch; run again.")
    tmp.replace(path)
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
