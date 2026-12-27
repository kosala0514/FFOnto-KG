#!/usr/bin/env python3
"""Download California live fuel moisture samples (NFMD, now in FEMS) as CSV.

No account or API key is needed, but FEMS refuses requests from Python (HTTP
403), so the sample file is downloaded in a web browser. The script then keeps
the California sites and adds their coordinates, taken from the public
"CA Live Fuel Moistures 2.0" map layer. Sites missing from that layer are left
out. Standard library only.

    python3 download_nfmd_fems.py                          # prints the link
    python3 download_nfmd_fems.py --samples downloaded.csv
    python3 download_nfmd_fems.py --samples downloaded.csv --include-dead
"""

import argparse
import calendar
import csv
import io
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

SAMPLES = "https://fems.fs2c.usda.gov/fuelmodel/sample/download"
SITES = ("https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
         "CA_Live_Fuel_Moistures_2/FeatureServer/0/query")
SITE_FIELDS = ["sites_siteId", "sites_siteName", "sites_latitude",
               "sites_longitude", "sites_elevation"]


def fetch(url, params):
    query = urllib.parse.urlencode(params)
    with urllib.request.urlopen(f"{url}?{query}", timeout=300) as resp:
        return resp.read().decode("utf-8-sig")


def sample_link(month):
    year, number = map(int, month.split("-"))
    last = calendar.monthrange(year, number)[1]
    return SAMPLES + "?" + urllib.parse.urlencode({
        "returnAll": "", "responseFormat": "csv", "siteId": "", "sampleId": "",
        "startDate": f"{month}-01T00:00:00.000Z",
        "endDate": f"{month}-{last}T23:00:00.000Z",
        "filterByFuelId": "", "filterByStatus": "Submitted",
        "filterByCategory": "All", "filterBySubCategory": "All",
        "filterByMethod": "All", "sortBy": "fuel_type", "sortOrder": "asc"},
        safe=",:")


def california_sites():
    """Return site ID -> attributes, reading the layer page by page."""
    sites, offset = {}, 0
    while True:
        data = json.loads(fetch(SITES, {
            "where": "sites_stateId='CA'", "outFields": ",".join(SITE_FIELDS),
            "returnGeometry": "false", "orderByFields": "OBJECTID",
            "resultOffset": offset, "f": "json"}))
        if "error" in data:
            sys.exit(f"Site layer error: {data['error']}")
        for feature in data["features"]:
            attrs = feature["attributes"]
            sites[str(attrs["sites_siteId"])] = attrs
        offset += len(data["features"])
        if not data.get("exceededTransferLimit"):
            return sites


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--samples", type=Path, help="CSV saved from the FEMS link")
    parser.add_argument("--include-dead", action="store_true",
                        help="also keep dead fuel samples")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if not args.samples:
        sys.exit("Open this link in a web browser, save the CSV, then rerun with "
                 f"--samples FILE:\n\n{sample_link(args.month)}")
    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "nfmd"

    text = args.samples.read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if "SiteId" not in (reader.fieldnames or []):
        sys.exit(f"{args.samples} is not a FEMS field sample CSV.")
    sites = california_sites()
    if not sites:
        sys.exit("The site layer returned no California sites.")

    rows, renamed = [], set()
    for row in reader:
        site = sites.get(row["SiteId"])
        if not site or (row["Category"] == "Dead" and not args.include_dead):
            continue
        if row["Site Name"].strip() != site["sites_siteName"].strip():
            renamed.add((row["SiteId"], row["Site Name"], site["sites_siteName"]))
        rows.append(row | {"Latitude": site["sites_latitude"],
                           "Longitude": site["sites_longitude"],
                           "Elevation": site["sites_elevation"]})

    out.mkdir(parents=True, exist_ok=True)
    path = out / f"fuel_samples_ca_{args.month}.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=reader.fieldnames + ["Latitude", "Longitude", "Elevation"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {len(rows)} samples from {len({r['SiteId'] for r in rows})} "
          f"California sites to {path}")
    for site_id, sample_name, layer_name in sorted(renamed):
        print(f"  check site {site_id}: '{sample_name}' vs '{layer_name}'")


if __name__ == "__main__":
    main()
