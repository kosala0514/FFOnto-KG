#!/usr/bin/env python3
"""Download CAL FIRE fire history and PAD-US protected areas around site S.

CAL FIRE's historic perimeters give a longer record than WFIGS for counting
fires and burned area (small fires are not all included). PAD-US is the USGS
inventory of protected areas, including national forests. Both are selected by
distance from site S; rerunning skips files already saved. Standard library
only.

    python3 download_reference_layers.py
    python3 download_reference_layers.py --radius-km 100
"""

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

SITE = (39.72982, -120.12423)  # lat, lon
LAYERS = {  # output name -> layer URL
    "calfire_perimeters": "https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/"
                          "services/California_Historic_Fire_Perimeters/FeatureServer/0",
    "padus_protected_areas": "https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/"
                             "services/Manager_Name_PADUS/FeatureServer/0",
}
BATCH = 20


def query(url, params, retries=6):
    body = urllib.parse.urlencode(params).encode()
    for attempt in range(1, retries + 1):
        with urllib.request.urlopen(f"{url}/query", data=body, timeout=300) as resp:
            data = json.load(resp)
        if "error" not in data:
            return data
        if data["error"].get("code") != 429 or attempt == retries:
            raise RuntimeError(data["error"])
        print("  rate limited; waiting 65 s")
        time.sleep(65)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--radius-km", type=float, default=50)
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/reference"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    for name, url in LAYERS.items():
        path = args.out / f"{name}_{args.radius_km:g}km.geojson"
        if path.exists():
            print(f"{path} exists, skipping")
            continue
        ids = sorted(query(url, {
            "where": "1=1", "geometry": f"{SITE[1]},{SITE[0]}",
            "geometryType": "esriGeometryPoint", "inSR": 4326,
            "distance": args.radius_km, "units": "esriSRUnit_Kilometer",
            "spatialRel": "esriSpatialRelIntersects",
            "returnIdsOnly": "true", "f": "json"}).get("objectIds") or [])
        features = []
        for i in range(0, len(ids), BATCH):
            features += query(url, {
                "objectIds": ",".join(map(str, ids[i:i + BATCH])),
                "outFields": "*", "outSR": 4326, "f": "geojson"})["features"]
        if len(features) != len(ids):
            raise RuntimeError(f"{name}: expected {len(ids)}, got {len(features)}")
        path.write_text(json.dumps({"type": "FeatureCollection", "features": features}),
                        encoding="utf-8")
        print(f"saved {len(features)} features to {path}")


if __name__ == "__main__":
    main()
