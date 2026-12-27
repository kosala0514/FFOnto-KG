#!/usr/bin/env python3
"""Download gridMET 100-hour and 1000-hour dead fuel moisture (daily, ~4 km).

Uses the THREDDS subset service to fetch only the California box and the
requested month, as NetCDF. Dates are gridMET calendar days. The box includes
parts of neighbouring states. Standard library only.

    python3 download_gridmet.py
"""

import argparse
import calendar
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://thredds.northwestknowledge.net/thredds/ncss/grid"
LAYERS = {  # file code -> variable name
    "fm100": "dead_fuel_moisture_100hr",
    "fm1000": "dead_fuel_moisture_1000hr",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    year, month = map(int, args.month.split("-"))
    last = calendar.monthrange(year, month)[1]
    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "gridmet"
    out.mkdir(parents=True, exist_ok=True)

    for code, variable in LAYERS.items():
        path = out / f"{code}_ca_{args.month}.nc"
        if path.exists() and not args.overwrite:
            print(f"{path} exists, skipping")
            continue
        query = urllib.parse.urlencode({
            "var": variable,
            "north": 42.02, "south": 32.52, "west": -124.49, "east": -114.12,
            "time_start": f"{args.month}-01T00:00:00Z",
            "time_end": f"{args.month}-{last}T00:00:00Z",
            "accept": "netcdf",  # netcdf4 fails on the server (HTTP 500)
        })
        url = f"{BASE}/agg_met_{code}_1979_CurrentYear_CONUS.nc?{query}"
        print(f"Downloading {variable}...")
        tmp = path.with_suffix(".tmp")
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(path)
        print(f"  saved {path} ({path.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
