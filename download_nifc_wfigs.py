#!/usr/bin/env python3
"""Download California fire incidents and perimeters from cc as GeoJSON.

Selects records whose fire discovery time falls in the given month (Pacific
time). Uses only the Python standard library.

    python3 download_nifc_wfigs.py                      # July 2026
    python3 download_nifc_wfigs.py --month 2026-08
    python3 download_nifc_wfigs.py --wildfires-only     # drop prescribed burns etc.
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services"

# name -> (service, field prefix, ids per request). The full-history services are
# used rather than "YearToDate" ones, which reset every January. Perimeter
# geometries are large, so they are requested in smaller batches.
LAYERS = {
    "incidents": ("WFIGS_Incident_Locations", "", 500),
    "perimeters": ("WFIGS_Interagency_Perimeters", "attr_", 50),
}


def request_json(url, params, retries=4):
    """POST to an ArcGIS endpoint, retrying on network and server errors."""
    body = urllib.parse.urlencode(params).encode()
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, data=body, timeout=120) as resp:
                data = json.load(resp)
            # ArcGIS reports many failures as HTTP 200 with an "error" object.
            if "error" in data:
                raise RuntimeError(data["error"])
            return data
        except (OSError, ValueError, RuntimeError) as exc:
            if attempt == retries:
                raise
            print(f"  attempt {attempt} failed ({exc}); retrying", file=sys.stderr)
            time.sleep(2 ** attempt)


def month_range_utc(month):
    """Return the UTC start and end of a Pacific-time calendar month."""
    tz = ZoneInfo("America/Los_Angeles")
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=tz)
    end = start.replace(year=start.year + start.month // 12,
                        month=start.month % 12 + 1)
    fmt = "%Y-%m-%d %H:%M:%S"
    return (start.astimezone(timezone.utc).strftime(fmt),
            end.astimezone(timezone.utc).strftime(fmt))


def download_layer(service, prefix, batch, month, wildfires_only):
    url = f"{BASE}/{service}/FeatureServer/0/query"
    start, end = month_range_utc(month)
    where = (f"{prefix}POOState = 'US-CA' "
             f"AND {prefix}FireDiscoveryDateTime >= TIMESTAMP '{start}' "
             f"AND {prefix}FireDiscoveryDateTime < TIMESTAMP '{end}'")
    if wildfires_only:
        where += f" AND {prefix}IncidentTypeCategory = 'WF'"

    # Fetch all matching IDs first, then the features in batches. This avoids
    # silently truncated results from the server's transfer limits.
    ids = request_json(url, {"where": where, "returnIdsOnly": "true",
                             "f": "json"}).get("objectIds") or []
    ids.sort()

    features = []
    for i in range(0, len(ids), batch):
        page = request_json(url, {
            "objectIds": ",".join(map(str, ids[i:i + batch])),
            "outFields": "*",
            "outSR": 4326,
            "f": "geojson",
        })
        features.extend(page["features"])
        print(f"  {len(features)}/{len(ids)}")

    if len(features) != len(ids):
        raise RuntimeError(f"expected {len(ids)} features, got {len(features)}")
    return {"type": "FeatureCollection", "features": features}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--out", type=Path, help="output folder "
                        "(default: california_wildfire_YYYY_MM/nifc_wfigs)")
    parser.add_argument("--wildfires-only", action="store_true",
                        help="keep only IncidentTypeCategory = WF")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing output files")
    args = parser.parse_args()

    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "nifc_wfigs"
    paths = {name: out / f"{name}_ca_{args.month}.geojson" for name in LAYERS}
    existing = [str(p) for p in paths.values() if p.exists()]
    if existing and not args.overwrite:
        sys.exit("Already exists (use --overwrite or --out):\n  " + "\n  ".join(existing))
    out.mkdir(parents=True, exist_ok=True)

    for name, (service, prefix, batch) in LAYERS.items():
        print(f"Downloading {name}...")
        data = download_layer(service, prefix, batch, args.month, args.wildfires_only)
        # Write to a temporary file so an interruption leaves no partial output.
        tmp = paths[name].with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(paths[name])
        print(f"  saved {len(data['features'])} features to {paths[name]}")


if __name__ == "__main__":
    main()
