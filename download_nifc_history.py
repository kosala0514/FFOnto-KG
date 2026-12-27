#!/usr/bin/env python3
"""Download WFIGS fire records and perimeters around site S for other years.

Selects by distance from site S and discovery date (UTC). The WFIGS services
hold mainly recent years, so early years may be empty. Standard library only.

    python3 download_nifc_history.py
    python3 download_nifc_history.py --years 2020 2025 --radius-km 30
"""

import argparse
import json
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services"
SITE = (39.72982, -120.12423)  # lat, lon
LAYERS = {  # name -> (service, field prefix, ids per request)
    "incidents": ("WFIGS_Incident_Locations", "", 500),
    "perimeters": ("WFIGS_Interagency_Perimeters", "attr_", 50),
}


def query(service, params):
    url = f"{BASE}/{service}/FeatureServer/0/query"
    body = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(url, data=body, timeout=120) as resp:
        data = json.load(resp)
    if "error" in data:
        raise RuntimeError(data["error"])
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--years", nargs=2, type=int, default=[2016, 2025],
                        metavar=("FIRST", "LAST"))
    parser.add_argument("--radius-km", type=float, default=20)
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/nifc_history"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    first, last = args.years

    for name, (service, prefix, batch) in LAYERS.items():
        ids = sorted(query(service, {
            "where": f"{prefix}FireDiscoveryDateTime >= TIMESTAMP '{first}-01-01 00:00:00' "
                     f"AND {prefix}FireDiscoveryDateTime < TIMESTAMP '{last + 1}-01-01 00:00:00'",
            "geometry": f"{SITE[1]},{SITE[0]}",
            "geometryType": "esriGeometryPoint", "inSR": 4326,
            "distance": args.radius_km, "units": "esriSRUnit_Kilometer",
            "spatialRel": "esriSpatialRelIntersects",
            "returnIdsOnly": "true", "f": "json",
        }).get("objectIds") or [])
        features = []
        for i in range(0, len(ids), batch):
            features += query(service, {
                "objectIds": ",".join(map(str, ids[i:i + batch])),
                "outFields": "*", "outSR": 4326, "f": "geojson"})["features"]
        if len(features) != len(ids):
            raise RuntimeError(f"{name}: expected {len(ids)}, got {len(features)}")
        path = args.out / f"{name}_site_{first}_{last}.geojson"
        path.write_text(json.dumps({"type": "FeatureCollection", "features": features}),
                        encoding="utf-8")
        print(f"saved {len(features)} {name} to {path}")


if __name__ == "__main__":
    main()
