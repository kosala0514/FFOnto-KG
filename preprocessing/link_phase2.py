#!/usr/bin/env python3
"""Link the Phase 2 data to event E and site S (EPSG:3310 distances).

Reads the output of preprocess_phase2.py and writes tables to
<data>/phase2/links. Distances are straight-line and 0 inside a polygon. They
are stored, not filtered to one r, so queries can choose r up to the limits
below. FWI is not calculated here.

    python3 preprocessing/link_phase2.py
    python3 preprocessing/link_phase2.py --area my_area.geojson --overwrite
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from link_to_fire import features, fire_id, project, read_csv, write_csv
from preprocess_phase2 import SITE, TO_M, reproject

# Scott & Burgan (2005) 40 fuel models: raster value -> (code, name)
FUEL_GROUPS = {
    101: [("GR1", "Short, sparse, dry climate grass"), ("GR2", "Low load, dry climate grass"),
          ("GR3", "Low load, very coarse, humid climate grass"),
          ("GR4", "Moderate load, dry climate grass"), ("GR5", "Low load, humid climate grass"),
          ("GR6", "Moderate load, humid climate grass"), ("GR7", "High load, dry climate grass"),
          ("GR8", "High load, very coarse, humid climate grass"),
          ("GR9", "Very high load, humid climate grass")],
    121: [("GS1", "Low load, dry climate grass-shrub"),
          ("GS2", "Moderate load, dry climate grass-shrub"),
          ("GS3", "Moderate load, humid climate grass-shrub"),
          ("GS4", "High load, humid climate grass-shrub")],
    141: [("SH1", "Low load, dry climate shrub"), ("SH2", "Moderate load, dry climate shrub"),
          ("SH3", "Moderate load, humid climate shrub"),
          ("SH4", "Low load, humid climate timber-shrub"), ("SH5", "High load, dry climate shrub"),
          ("SH6", "Low load, humid climate shrub"), ("SH7", "Very high load, dry climate shrub"),
          ("SH8", "High load, humid climate shrub"), ("SH9", "Very high load, humid climate shrub")],
    161: [("TU1", "Low load, dry climate timber-grass-shrub"),
          ("TU2", "Moderate load, humid climate timber-shrub"),
          ("TU3", "Moderate load, humid climate timber-grass-shrub"),
          ("TU4", "Dwarf conifer with understory"),
          ("TU5", "Very high load, dry climate timber-shrub")],
    181: [("TL1", "Low load, compact conifer litter"), ("TL2", "Low load broadleaf litter"),
          ("TL3", "Moderate load conifer litter"), ("TL4", "Small downed logs"),
          ("TL5", "High load conifer litter"), ("TL6", "Moderate load broadleaf litter"),
          ("TL7", "Large downed logs"), ("TL8", "Long-needle litter"),
          ("TL9", "Very high load broadleaf litter")],
    201: [("SB1", "Low load activity fuel"),
          ("SB2", "Moderate load activity fuel or low load blowdown"),
          ("SB3", "High load activity fuel or moderate load blowdown"),
          ("SB4", "High load blowdown")],
}
FUELS = {start + i: model for start, group in FUEL_GROUPS.items()
         for i, model in enumerate(group)}
FUELS.update({91: ("NB1", "Urban or developed"), 92: ("NB2", "Snow or ice"),
              93: ("NB3", "Agricultural"), 98: ("NB8", "Open water"),
              99: ("NB9", "Bare ground")})


def km(a, b):
    return round(float(a.distance(b)) / 1000, 3)


def load(path):
    """(properties, projected geometry) for each feature."""
    items = features(path)
    if not items:
        return []
    geoms = project(np.array([shape(f["geometry"]) for f in items]))
    return [(f["properties"], g) for f, g in zip(items, geoms)]


def link_fuels(ctx):
    """Cells per fuel model inside E, and inside area A if one is given."""
    import rasterio
    from rasterio.features import geometry_mask

    areas = {"event": ctx.event}
    if ctx.area:
        data = json.loads(ctx.area.read_text(encoding="utf-8"))
        parts = [shape(f["geometry"]) for f in data.get("features", [data])]
        areas[ctx.area.stem] = reproject(unary_union(parts), TO_M)

    rows = []
    with rasterio.open(ctx.data / "fbfm40_box.tif") as src:
        grid = src.read(1)
        cell_ha = abs(src.transform.a * src.transform.e) / 10_000
        for name, area in areas.items():
            inside = ~geometry_mask([mapping(area)], grid.shape, src.transform)
            values, counts = np.unique(grid[inside], return_counts=True)
            total = counts.sum()
            covered = total * cell_ha / (area.area / 10_000)
            if not total or covered < 0.99:
                print(f"  warning: the raster covers {covered:.0%} of area '{name}'")
            for value, count in sorted(zip(values, counts), key=lambda v: -v[1]):
                code, label = FUELS.get(int(value), (None, "No data"))
                rows.append({"area": name, "fbfm40_value": int(value), "code": code,
                             "name": label, "burnable": bool(code) and code[:2] != "NB",
                             "area_ha": round(float(count) * cell_ha, 2),
                             "share_pct": round(100 * float(count) / total, 2)})
    return rows


def link_dead_fuel(ctx):
    """Daily means over E, weighted by each cell's area inside the perimeter."""
    days = defaultdict(list)
    for r in read_csv(ctx.data / "dead_fuel_moisture_event.csv"):
        days[r["date"]].append(r)
    rows = []
    for day, cells in sorted(days.items()):
        row = {"event_id": ctx.event_id, "date": day}
        for column in ("fm100_pct", "fm1000_pct"):
            used = [(float(c[column]), float(c["area_in_event_ha"]))
                    for c in cells if c[column]]
            weight = sum(w for _, w in used)
            row[column] = round(sum(v * w for v, w in used) / weight, 2) if weight else None
            row[f"{column}_cells"] = len(used)
        rows.append(row)
    return rows


def link_wind(ctx):
    """Which grid point stands for site S in each wind source."""
    summary = json.loads((ctx.data / "reports/cleaning_summary.json")
                         .read_text(encoding="utf-8"))
    site = reproject(shape({"type": "Point", "coordinates": SITE[::-1]}), TO_M)
    rows = []
    for source, step in (("HRRR", "wind_hrrr"), ("Open-Meteo", "wind_openmeteo")):
        s = summary[step]
        point = reproject(shape({"type": "Point", "coordinates":
                                 (s["grid_longitude"], s["grid_latitude"])}), TO_M)
        rows.append({"source": source, "grid_latitude": s["grid_latitude"],
                     "grid_longitude": s["grid_longitude"], "km_from_site": km(point, site),
                     "preferred": source == "HRRR", "table": f"site_wind_{step.split('_')[1]}.csv"})
    return rows


def link_fire_history(ctx):
    """One row per source record with its distance to S and any match."""
    site = reproject(shape({"type": "Point", "coordinates": SITE[::-1]}), TO_M)
    plain = lambda v: "".join(c for c in str(v or "").upper() if c.isalnum())

    wfigs = {}  # IrwinID -> record; a perimeter replaces the incident point
    for p, g in load(ctx.data / "wfigs_incidents.geojson"):
        wfigs[fire_id(p.get("IrwinID"))] = {
            "name": p.get("IncidentName"), "type": p.get("IncidentTypeCategory"),
            "date": p.get("FireDiscoveryDateTime_utc"),
            "area_ha": p.get("IncidentSize_ha"), "geom": g, "from": "incident_point"}
    for p, g in load(ctx.data / "wfigs_perimeters.geojson"):
        key = fire_id(p.get("poly_IRWINID") or p.get("attr_IrwinID"))
        old = wfigs.get(key, {})
        wfigs[key or f"POLY{p['OBJECTID']}"] = {
            "name": old.get("name") or p.get("attr_IncidentName"),
            "type": old.get("type") or p.get("attr_IncidentTypeCategory"),
            "date": old.get("date") or p.get("attr_FireDiscoveryDateTime_utc"),
            "area_ha": old.get("area_ha") or p.get("attr_IncidentSize_ha") or p.get("area_ha"),
            "geom": g, "from": "perimeter"}

    calfire = load(ctx.data / "calfire_perimeters.geojson")
    matches, matched_calfire = {}, {}
    for p, g in calfire:
        irwin = fire_id(p.get("irwin_id"))
        if irwin in wfigs and irwin not in matches:
            matched_calfire[p["source_id"]] = (irwin, "irwin_id")
            matches[irwin] = p["source_id"]
    for p, g in calfire:  # then same year and name, within 1 km
        if p["source_id"] in matched_calfire or not plain(p["name"]):
            continue
        for key, w in wfigs.items():
            if (key not in matches and str(w["date"])[:4] == str(p["year"])
                    and plain(w["name"]) == plain(p["name"]) and g.distance(w["geom"]) <= 1000):
                matched_calfire[p["source_id"]] = (key, "year_name_distance")
                matches[key] = p["source_id"]
                break

    rows = []
    for p, g in calfire:
        other, how = matched_calfire.get(p["source_id"], (None, None))
        rows.append({"source": "CAL FIRE", "record_id": p["source_id"], "name": p["name"],
                     "type": None, "year": p["year"],
                     "area_ha": p["reported_area_ha"] or p["area_ha"],
                     "distance_km": km(g, site), "measured_from": "perimeter",
                     "same_fire_record_id": other, "matched_by": how})
    for key, w in wfigs.items():
        other = matches.get(key)
        rows.append({"source": "WFIGS", "record_id": key, "name": w["name"], "type": w["type"],
                     "year": str(w["date"] or "")[:4] or None, "area_ha": w["area_ha"],
                     "distance_km": km(w["geom"], site), "measured_from": w["from"],
                     "same_fire_record_id": other,
                     "matched_by": matched_calfire[other][1] if other else None})
    return sorted(rows, key=lambda r: (str(r["year"]), r["distance_km"]))


def link_roads(ctx):
    outline = ctx.event.boundary
    rows = []
    for p, g in load(ctx.data / "osm_roads.geojson"):
        distance = km(g, ctx.event)
        if distance <= ctx.road_km:
            rows.append({"event_id": ctx.event_id, "osm_id": p["osm_id"],
                         "highway": p["highway"], "name": p["name"], "ref": p["ref"],
                         "crosses_perimeter": bool(g.intersects(outline)),
                         "intersects_event": distance == 0, "distance_km": distance})
    return sorted(rows, key=lambda r: (r["distance_km"], r["osm_id"]))


def link_areas(ctx):
    """PAD-US units and OSM forests near E. OSM copies of a PAD-US unit are marked."""
    padus = load(ctx.data / "protected_areas_padus.geojson")
    rows = []

    def row(source, key, name, category, g, same=None):
        distance = km(g, ctx.event)
        if distance <= ctx.area_km:
            inside = g.intersection(ctx.event).area if distance == 0 else 0
            rows.append({"event_id": ctx.event_id, "source": source, "area_id": key,
                         "name": name, "category": category,
                         "intersects_event": distance == 0,
                         "overlap_ha": round(inside / 10_000, 2), "distance_km": distance,
                         "same_area_as": same})

    for p, g in padus:
        row("PAD-US", p["unit_id"], p["unit_name"], p["designation_type"], g)
    for p, g in load(ctx.data / "osm_forests_protected.geojson"):
        best, score = None, 0.5  # same area if more than half of the union is shared
        for q, h in padus:
            if not g.intersects(h):
                continue
            shared = g.intersection(h).area
            ratio = shared / (g.area + h.area - shared)
            if ratio > score:
                best, score = q["unit_id"], ratio
        row("OSM", p["osm_id"], p["name"], p["category"], g, best)
    return sorted(rows, key=lambda r: (r["distance_km"], r["source"], str(r["name"])))


def link_live_fuel(ctx):
    """One row per sampling site, nearest to S first."""
    sites = defaultdict(list)
    for r in read_csv(ctx.data / "live_fuel_moisture.csv"):
        sites[r["site_id"]].append(r)
    rows = [{"site_id": key, "site_name": s[0]["site_name"],
             "km_from_site": float(s[0]["km_from_site"]), "samples": len(s),
             "first_sampled": min(r["sampled_utc"] for r in s)[:10],
             "last_sampled": max(r["sampled_utc"] for r in s)[:10],
             "species": "; ".join(sorted({r["species"] for r in s}))}
            for key, s in sites.items()]
    rows.sort(key=lambda r: r["km_from_site"])
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return rows


TABLES = {"event_fuel_models": link_fuels, "event_dead_fuel_daily": link_dead_fuel,
          "site_wind_source": link_wind, "site_fire_history": link_fire_history,
          "event_road": link_roads, "event_protected_area": link_areas,
          "site_live_fuel_site": link_live_fuel}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("processed_2026_07"),
                        help="Phase 1 cleaned data folder (default: %(default)s)")
    parser.add_argument("--event", default="ELEPHANT", help="default: %(default)s")
    parser.add_argument("--area", type=Path, help="GeoJSON of area A (longitude/latitude)")
    parser.add_argument("--road-km", type=float, default=20,
                        help="keep roads this close to E (default: %(default)s)")
    parser.add_argument("--area-km", type=float, default=20,
                        help="keep forests and protected areas this close (default: %(default)s)")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    matches = [f for f in features(args.data / "perimeters.geojson")
               if str(f["properties"].get("attr_IncidentName")).upper() == args.event.upper()]
    if len(matches) != 1:
        sys.exit(f"Expected one perimeter named {args.event}, found {len(matches)}.")
    args.event_id = fire_id(matches[0]["properties"].get("poly_IRWINID"))
    args.event = reproject(shape(matches[0]["geometry"]), TO_M)
    args.data = args.data / "phase2"
    if not args.data.is_dir():
        sys.exit(f"No {args.data}. Run preprocess_phase2.py first.")
    out = args.data / "links"
    if out.exists() and any(out.iterdir()) and not args.overwrite:
        sys.exit(f"{out} is not empty (use --overwrite).")
    out.mkdir(exist_ok=True)

    summary = {"crs": "EPSG:3310", "event_id": args.event_id,
               "limits_km": {"road": args.road_km, "protected_area": args.area_km}}
    for name, link in TABLES.items():
        rows = link(args)
        write_csv(out / f"{name}.csv", rows, list(rows[0]) if rows else [])
        summary[name] = len(rows)
    (out / "link_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
