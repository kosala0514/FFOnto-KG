#!/usr/bin/env python3
"""Link facilities, hotspots and weather stations to fires (EPSG:3310 distances).

Reads the output of preprocess.py and writes link tables to <data>/links.
Distances are straight-line, from the edge of the mapped perimeter, and are 0
inside it. Facilities and weather stations of fires without a perimeter are
measured from the incident point. Hotspots are linked to perimeters only.

    python3 preprocessing/link_to_fire.py
    python3 preprocessing/link_to_fire.py --facility-km 20 --hotspot-km 0.5
"""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry import shape

TO_METRES = Transformer.from_crs("EPSG:4326", "EPSG:3310", always_xy=True).transform

# facility type -> identifier field in the cleaned GeoJSON
FACILITIES = {"hospitals": "ID", "public_schools": "NCESID",
              "private_schools": "NCESID", "fire_stations": "ID"}


def project(geoms):
    """Longitude/latitude geometries to California Albers metres."""
    return shapely.transform(
        geoms, lambda xy: np.column_stack(TO_METRES(xy[:, 0], xy[:, 1])))


def fire_id(value):
    return str(value or "").strip("{} ").upper()


def features(path):
    return json.loads(path.read_text(encoding="utf-8"))["features"]


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path, rows, fields):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def load_fires(data):
    """One record per fire: its perimeter if mapped, else its incident point."""
    fires = {}
    for f in features(data / "incidents.geojson"):
        p = f["properties"]
        key = fire_id(p.get("IrwinID"))
        if not key:
            continue
        fires[key] = {
            "fire_id": key, "name": p.get("IncidentName"),
            "type": p.get("IncidentTypeCategory"),
            "discovered_utc": p.get("FireDiscoveryDateTime_utc"),
            "contained_utc": p.get("ContainmentDateTime_utc"),
            "measured_from": "incident_point",
            "geometry": shape(f["geometry"]) if f.get("geometry") else None}
    for f in features(data / "perimeters.geojson"):
        p = f["properties"]
        key = fire_id(p.get("poly_IRWINID"))
        if not key:
            continue
        fire = fires.setdefault(key, {"fire_id": key})
        for field, source in [("name", "attr_IncidentName"),
                              ("type", "attr_IncidentTypeCategory"),
                              ("discovered_utc", "attr_FireDiscoveryDateTime_utc"),
                              ("contained_utc", "attr_ContainmentDateTime_utc")]:
            fire[field] = fire.get(field) or p.get(source)
        fire["measured_from"] = "perimeter"
        fire["geometry"] = shape(f["geometry"])
    result = [f for f in fires.values() if f["geometry"] is not None]
    if not result:
        sys.exit("No fires with geometry found.")
    for fire, geom in zip(result, project(np.array([f["geometry"] for f in result]))):
        fire["geometry"] = geom
    return result


class Points:
    """Projected points with a spatial index."""

    def __init__(self, records, lonlat):
        self.records = records
        xy = np.array(lonlat, dtype=float).reshape(-1, 2)
        self.geoms = project(shapely.points(xy))
        self.tree = shapely.STRtree(self.geoms)

    def near(self, geometry, km):
        """(distance_km, record) pairs within km of geometry, nearest first."""
        found = self.tree.query(geometry, predicate="dwithin", distance=km * 1000)
        metres = shapely.distance(self.geoms[found], geometry)
        return [(round(float(metres[i]) / 1000, 3), self.records[found[i]])
                for i in np.argsort(metres, kind="stable")]


def relation(fire, distance):
    inside = fire["measured_from"] == "perimeter" and distance == 0
    return "inside" if inside else "within_distance"


def link_facilities(data, fires, km):
    rows = []
    for kind, id_field in FACILITIES.items():
        items = features(data / f"{kind}.geojson")
        points = Points([f["properties"] for f in items],
                        [f["geometry"]["coordinates"][:2] for f in items])
        for fire in fires:
            for rank, (dist, p) in enumerate(points.near(fire["geometry"], km), 1):
                rows.append({"fire_id": fire["fire_id"], "facility_type": kind,
                             "facility_id": p.get(id_field), "name": p.get("NAME"),
                             "relation": relation(fire, dist), "distance_km": dist,
                             "rank_in_type": rank,
                             "measured_from": fire["measured_from"]})
    return rows


def link_stations(data, fires, km):
    stations = [s for s in read_csv(data / "stations.csv")
                if s["latitude"] and s["longitude"]]
    points = Points(stations, [(s["longitude"], s["latitude"]) for s in stations])
    return [{"fire_id": fire["fire_id"], "station_id": s["station_id"],
             "relation": relation(fire, dist), "distance_km": dist, "rank": rank,
             "measured_from": fire["measured_from"]}
            for fire in fires
            for rank, (dist, s) in enumerate(points.near(fire["geometry"], km), 1)]


def link_hotspots(data, fires, km):
    spots = read_csv(data / "hotspots.csv")
    points = Points(spots, [(s["longitude"], s["latitude"]) for s in spots])
    matches = defaultdict(list)
    for fire in fires:
        found_on = (fire.get("discovered_utc") or "")[:10]
        if fire["measured_from"] != "perimeter" or not found_on:
            continue
        for dist, spot in points.near(fire["geometry"], km):
            # Same UTC day is allowed: a satellite may see a fire before it is
            # reported. ISO dates compare correctly as text.
            if found_on <= spot["acquired_utc"][:10]:
                matches[spot["hotspot_id"]].append((dist, fire, spot))

    rows = []
    for hotspot_id, found in sorted(matches.items()):
        found.sort(key=lambda m: (m[0], m[1]["fire_id"]))
        for rank, (dist, fire, spot) in enumerate(found, 1):
            contained = fire.get("contained_utc")
            rows.append({
                "fire_id": fire["fire_id"], "hotspot_id": hotspot_id,
                "relation": relation(fire, dist), "distance_km": dist,
                "fire_rank_for_hotspot": rank,
                "acquired_utc": spot["acquired_utc"],
                "after_containment": bool(contained
                                          and spot["acquired_utc"] > contained),
                "hotspot_type": spot["hotspot_type"]})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("processed_2026_07"),
                        help="cleaned data folder (default: %(default)s)")
    parser.add_argument("--facility-km", type=float, default=10,
                        help="default: %(default)s")
    parser.add_argument("--hotspot-km", type=float, default=1,
                        help="default: %(default)s")
    parser.add_argument("--station-km", type=float, default=50,
                        help="weather stations (default: %(default)s)")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing link files")
    args = parser.parse_args()

    if not (args.data / "perimeters.geojson").exists():
        sys.exit(f"No cleaned data in {args.data}. Run preprocess.py first.")
    out = args.data / "links"
    if out.exists() and any(out.iterdir()) and not args.overwrite:
        sys.exit(f"{out} is not empty (use --overwrite).")
    out.mkdir(exist_ok=True)

    fires = load_fires(args.data)
    write_csv(out / "fires.csv",
              [{k: v for k, v in f.items() if k != "geometry"} for f in fires],
              ["fire_id", "name", "type", "discovered_utc", "contained_utc",
               "measured_from"])

    tables = {
        "fire_facility": (link_facilities(args.data, fires, args.facility_km),
                          ["fire_id", "facility_type", "facility_id", "name",
                           "relation", "distance_km", "rank_in_type",
                           "measured_from"]),
        "fire_weather_station": (link_stations(args.data, fires, args.station_km),
                                 ["fire_id", "station_id", "relation",
                                  "distance_km", "rank", "measured_from"]),
        "fire_hotspot": (link_hotspots(args.data, fires, args.hotspot_km),
                         ["fire_id", "hotspot_id", "relation", "distance_km",
                          "fire_rank_for_hotspot", "acquired_utc",
                          "after_containment", "hotspot_type"]),
    }
    summary = {"crs": "EPSG:3310",
               "limits_km": {"facility": args.facility_km,
                             "hotspot": args.hotspot_km,
                             "weather_station": args.station_km},
               "fires": dict(Counter(f["measured_from"] for f in fires))}
    for name, (rows, fields) in tables.items():
        write_csv(out / f"{name}.csv", rows, fields)
        summary[name] = {"links": len(rows),
                         "fires_linked": len({r["fire_id"] for r in rows})}
    (out / "link_summary.json").write_text(json.dumps(summary, indent=2),
                                           encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
