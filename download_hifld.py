#!/usr/bin/env python3
"""Download California hospitals, schools and fire stations (HIFLD) as GeoJSON.

HIFLD Open was shut down in 2025, so this reads public copies of its layers
hosted on ArcGIS Online by other agencies. These are fixed reference snapshots:
there is no July 2026 version to select. Standard library only.

    python3 download_hifld.py
    python3 download_hifld.py --overwrite
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

NOAA = "https://services2.arcgis.com/C8EMgrsFcRFL6LrL/arcgis/rest/services"
FEMA = "https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services"

# output name -> layer URL
LAYERS = {
    "hospitals": f"{NOAA}/Hospitals/FeatureServer/0",           # 2018-19 data
    "public_schools": f"{NOAA}/Public_Schools/FeatureServer/0",  # 2018-19 data
    "fire_stations": f"{NOAA}/Fire_Stations/FeatureServer/0",    # 2019 copy
    "private_schools": f"{FEMA}/Private_Schools_RAPT/FeatureServer/4",  # newer
}
BATCH = 500


def request_json(url, params, retries=4):
    """POST to an ArcGIS endpoint, retrying on network and server errors."""
    body = urllib.parse.urlencode(params).encode()
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(url, data=body, timeout=120) as resp:
                data = json.load(resp)
            if "error" in data:
                raise RuntimeError(data["error"])
            return data
        except (OSError, ValueError, RuntimeError) as exc:
            if attempt == retries:
                raise
            print(f"  attempt {attempt} failed ({exc}); retrying", file=sys.stderr)
            time.sleep(2 ** attempt)


def download_layer(url):
    ids = request_json(f"{url}/query", {"where": "STATE = 'CA'",
                                        "returnIdsOnly": "true",
                                        "f": "json"}).get("objectIds") or []
    if not ids:
        raise RuntimeError("no California records; the layer may have changed")
    ids.sort()

    features = []
    for i in range(0, len(ids), BATCH):
        page = request_json(f"{url}/query", {
            "objectIds": ",".join(map(str, ids[i:i + BATCH])),
            "outFields": "*",
            "outSR": 4326,
            "f": "geojson",
        })
        features.extend(page["features"])

    if len(features) != len(ids):
        raise RuntimeError(f"expected {len(ids)} features, got {len(features)}")
    return {"type": "FeatureCollection", "features": features}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/hifld"),
                        help="output folder (default: %(default)s)")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing files")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    sources_path = args.out / "sources.json"
    sources = (json.loads(sources_path.read_text(encoding="utf-8"))
               if sources_path.exists() else {})
    failed = []

    for name, url in LAYERS.items():
        path = args.out / f"{name}_ca.geojson"
        if path.exists() and not args.overwrite:
            print(f"{name}: already exists, skipping")
            continue
        print(f"Downloading {name}...")
        try:
            data = download_layer(url)
        except Exception as exc:  # carry on with the other layers
            print(f"  FAILED: {exc}", file=sys.stderr)
            failed.append(name)
            continue
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
        print(f"  saved {len(data['features'])} features to {path}")

        # Record provenance, since these are third-party copies.
        sources[name] = {
            "url": url,
            "retrieved": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "features": len(data["features"]),
        }
        sources_path.write_text(json.dumps(sources, indent=2), encoding="utf-8")

    if failed:
        sys.exit(f"Failed: {', '.join(failed)}. Rerun to retry.")


if __name__ == "__main__":
    main()
