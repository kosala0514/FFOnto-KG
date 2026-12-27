#!/usr/bin/env python3
"""Inspect and clean the Phase 2 downloads. Raw files are only read.

Times are UTC (daily products keep calendar dates), units are metric, polygons
are repaired, distances and areas use California Albers (EPSG:3310). Gaps are
reported, never filled. FWI itself, fuel shares and intersections come later.

    pip install -r preprocessing/requirements-phase2.txt
    python3 preprocessing/preprocess_phase2.py --inspect-only
    python3 preprocessing/preprocess_phase2.py
    python3 preprocessing/preprocess_phase2.py --only nfmd fuel_models

Run from the project folder, after preprocess.py (event E's perimeter is read
from its output). Results go to processed_YYYY_MM/phase2/.
"""

import argparse
import hashlib
import json
import math
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from pyproj import Transformer
from shapely import make_valid, transform
from shapely.geometry import MultiPolygon, Point, box, mapping, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from preprocess import (ACRE_HA, AREA_CRS, MISSING, Profile, clean_nifc_properties,
                        number, polygon_parts, read_json, read_rows, to_utc,
                        write_csv, write_geojson)

SITE = (39.72982, -120.12423)  # lat, lon
NOON_UTC = 20  # noon Pacific Standard Time, the FWI observation hour
TO_M = Transformer.from_crs("EPSG:4326", AREA_CRS, always_xy=True).transform
TO_DEG = Transformer.from_crs(AREA_CRS, "EPSG:4326", always_xy=True).transform


def reproject(geom, function):
    return transform(geom, lambda xy: np.column_stack(function(xy[:, 0], xy[:, 1])))


def repair(geom, stats):
    """Return a valid (Multi)Polygon, or None if nothing is left."""
    if not geom.is_valid:
        geom = make_valid(geom)
        stats["repaired"] += 1
    parts = polygon_parts(geom)
    if not parts:
        return None
    geom = parts[0] if len(parts) == 1 else MultiPolygon(parts)
    return geom if geom.is_valid else make_valid(geom)


def feature(geom, props):
    return {"type": "Feature", "properties": props, "geometry": mapping(geom)}


def hectares(geom):
    return round(reproject(geom, TO_M).area / 10_000, 4)


# ---------------------------------------------------------------- inspection

def inspect(raw, reports):
    """Missing counts per field for the tabular and vector files."""
    table = []
    for path in sorted([*raw.glob("reference/*.geojson"),
                        *raw.glob("nifc_history/*.geojson"),
                        *raw.glob("nfmd/fuel_samples_ca_*.csv")]):
        records = (read_rows(path) if path.suffix == ".csv" else
                   (f["properties"] for f in read_json(path)["features"]))
        profile = Profile()
        for record in records:
            profile.add(record)
        table.extend(profile.table(path.stem))
        print(f"  {path.stem}: {profile.rows} records")
    write_csv(reports / "field_profile.csv", table)


# ------------------------------------------------------------------ cleaning

def clean_fire_history(ctx):
    """CAL FIRE and WFIGS history. The two overlap: matches are flagged."""
    result, wfigs_ids = {}, set()
    norm = lambda v: str(v or "").strip("{} ").upper()

    for path in sorted(ctx.raw.glob("nifc_history/*.geojson")):
        name = "wfigs_" + path.stem.split("_")[0]
        stats, seen, points, kept = Counter(), set(), defaultdict(list), []
        id_key = "poly_IRWINID" if "perimeters" in name else "IrwinID"
        for f in read_json(path)["features"]:
            stats["read"] += 1
            if f["properties"].get("poly_DeleteThis") == "Yes" or not f["geometry"]:
                stats["dropped_deleted_or_no_geometry"] += 1
                continue
            props = clean_nifc_properties(f["properties"])
            irwin = norm(props.get(id_key))
            geom = shape(f["geometry"])
            exact = (irwin, geom.wkb) if irwin else json.dumps(props, sort_keys=True)
            if exact in seen:
                stats["duplicates_removed"] += 1
                continue
            seen.add(exact)
            wfigs_ids.add(irwin)
            if geom.geom_type == "Point":
                points[geom.wkb].append(irwin)
            else:
                geom = repair(geom, stats)
                if geom is None:
                    stats["dropped_empty_after_repair"] += 1
                    continue
                props["area_ha"] = hectares(geom)
            kept.append(feature(geom, props))
        stats["points_shared_by_several_ids"] = sum(len(v) > 1 for v in points.values())
        write_geojson(ctx.out / f"{name}.geojson", kept)
        stats["written"] = len(kept)
        result[name] = dict(stats)

    for path in sorted(ctx.raw.glob("reference/calfire_perimeters_*.geojson")):
        stats, seen, kept = Counter(), set(), []
        for f in read_json(path)["features"]:
            stats["read"] += 1
            p = f["properties"]
            geom = repair(shape(f["geometry"]), stats) if f["geometry"] else None
            if geom is None:
                stats["dropped_no_geometry"] += 1
                continue
            key = (p.get("YEAR_"), p.get("FIRE_NAME"), geom.wkb)
            if key in seen:
                stats["duplicates_removed"] += 1
                continue
            seen.add(key)
            text = lambda k: str(p.get(k) or "").strip() or None
            day = lambda k: (to_utc(p.get(k)) or "")[:10] or None  # a date only
            acres = number(p.get("GIS_ACRES"))
            kept.append(feature(geom, {
                "source_id": p.get("OBJECTID"), "year": p.get("YEAR_"),
                "name": text("FIRE_NAME"), "agency": text("AGENCY"),
                "cause_code": p.get("CAUSE"), "irwin_id": text("IRWINID"),
                "alarm_date": day("ALARM_DATE"), "containment_date": day("CONT_DATE"),
                "reported_area_ha": None if acres is None else round(acres * ACRE_HA, 4),
                "area_ha": hectares(geom),
                "also_in_wfigs": bool(norm(p.get("IRWINID"))) and
                                 norm(p.get("IRWINID")) in wfigs_ids}))
        write_geojson(ctx.out / "calfire_perimeters.geojson", kept)
        stats["written"] = len(kept)
        result["calfire"] = dict(stats)
    return result


def clean_protected_areas(ctx):
    """PAD-US: merge the pieces of each unit so its area is counted once."""
    stats, groups = Counter(), defaultdict(list)
    for path in sorted(ctx.raw.glob("reference/padus_*.geojson")):
        for f in read_json(path)["features"]:
            stats["read"] += 1
            p = f["properties"]
            geom = repair(shape(f["geometry"]), stats) if f["geometry"] else None
            if geom is None:
                stats["dropped_no_geometry"] += 1
                continue
            # Proclamation outlines include private land, so keep them apart.
            key = ((p.get("Unit_Nm") or "").strip(), p.get("Des_Tp"),
                   p.get("FeatClass") == "Proclamation")
            groups[key].append((geom, p))
    kept = []
    for (name, designation, proclamation), items in sorted(
            groups.items(), key=lambda kv: (kv[0][0], str(kv[0][1]), kv[0][2])):
        geom = repair(unary_union([g for g, _ in items]), stats)
        values = lambda k: sorted({str(p[k]) for _, p in items if p.get(k)})
        unit_id = hashlib.sha1(f"{name}|{designation}|{proclamation}".encode()).hexdigest()
        kept.append(feature(geom, {
            "unit_id": unit_id[:12], "unit_name": name, "designation_type": designation,
            "proclamation_boundary": proclamation,
            "feature_classes": values("FeatClass"), "managers": values("Mang_Name"),
            "gap_status": values("GAP_Sts"), "source_parts": len(items),
            "area_ha": hectares(geom)}))
    write_geojson(ctx.out / "protected_areas_padus.geojson", kept)
    stats["written"] = len(kept)
    return dict(stats)


def clean_nfmd(ctx):
    stats, rows, seen = Counter(), [], set()
    for path in sorted(ctx.raw.glob("nfmd/fuel_samples_ca_*.csv")):
        for r in read_rows(path):
            stats["read"] += 1
            r = {("Date" if k.startswith("Date-Time") else k): v.strip()
                 for k, v in r.items()}
            sampled = to_utc(r["Date"])
            value = number(r["Sample Avg Value"])
            lat, lon = number(r["Latitude"]), number(r["Longitude"])
            if r["Category"] == "Dead":
                stats["dropped_dead_fuel"] += 1
                continue
            if sampled is None or value is None or lat is None or lon is None:
                stats["dropped_missing_time_value_or_location"] += 1
                continue
            if not 0 < value <= 500:
                stats["dropped_out_of_range"] += 1
                continue
            key = (r["SiteId"], sampled, r["Fuel Type"], r["Sub-Category"])
            if key in seen:
                stats["duplicates_removed"] += 1
                continue
            seen.add(key)
            feet = number(r["Elevation"])
            site_x, site_y = TO_M(SITE[1], SITE[0])
            x, y = TO_M(lon, lat)
            rows.append({
                "sample_id": r["Sample Id"], "sampled_utc": sampled,
                "site_id": r["SiteId"], "site_name": r["Site Name"],
                "latitude": lat, "longitude": lon,
                "elevation_m": None if feet is None else round(feet * 0.3048, 1),
                "species": r["Fuel Type"], "category": r["Category"],
                "sub_category": r["Sub-Category"] or None,
                "method": r["Method"] or "Unknown", "live_fuel_moisture_pct": value,
                "km_from_site": round(math.hypot(x - site_x, y - site_y) / 1000, 2)})
    rows.sort(key=lambda r: (r["sampled_utc"], r["site_id"], r["species"]))
    write_csv(ctx.out / "live_fuel_moisture.csv", rows)
    stats["written"] = len(rows)
    return dict(stats)


def clean_dead_fuel(ctx):
    """gridMET 100-hour and 1000-hour moisture for the cells touching event E."""
    import netCDF4
    values, weights, stats = defaultdict(dict), {}, Counter()
    for code, column in (("fm100", "fm100_pct"), ("fm1000", "fm1000_pct")):
        path = next(ctx.raw.glob(f"gridmet/{code}_ca_*.nc"))
        with netCDF4.Dataset(path) as data:
            var = next(v for n, v in data.variables.items() if n.startswith("dead_fuel"))
            lats, lons = data["lat"][:], data["lon"][:]
            days = netCDF4.num2date(data["day"][:], data["day"].units)
            half_y, half_x = abs(lats[1] - lats[0]) / 2, abs(lons[1] - lons[0]) / 2
            west, south, east, north = ctx.event.bounds
            cells = []
            for i, lat in enumerate(lats):
                if not south - half_y <= lat <= north + half_y:
                    continue
                for j, lon in enumerate(lons):
                    if not west - half_x <= lon <= east + half_x:
                        continue
                    cell = box(lon - half_x, lat - half_y, lon + half_x, lat + half_y)
                    part = cell.intersection(ctx.event)
                    if not part.is_empty:
                        cells.append((i, j))
                        weights[(round(float(lat), 5), round(float(lon), 5))] = hectares(part)
            for t, day in enumerate(days):
                grid = var[t]  # netCDF4 applies the scale factor and no-data mask
                for i, j in cells:
                    key = (day.strftime("%Y-%m-%d"), round(float(lats[i]), 5),
                           round(float(lons[j]), 5))
                    if np.ma.is_masked(grid[i, j]):
                        stats[f"missing_{code}"] += 1
                        values[key].setdefault(column, None)
                    else:
                        values[key][column] = round(float(grid[i, j]), 1)
    rows = [{"date": d, "latitude": la, "longitude": lo, "area_in_event_ha": weights[(la, lo)],
             "fm100_pct": v.get("fm100_pct"), "fm1000_pct": v.get("fm1000_pct")}
            for (d, la, lo), v in sorted(values.items())]
    write_csv(ctx.out / "dead_fuel_moisture_event.csv", rows)
    stats.update(cells=len(weights), days=len({r["date"] for r in rows}), written=len(rows))
    return dict(stats)


def clean_fwi_inputs(ctx):
    """Daily noon values and 24-hour rain at site S. FWI is not calculated here."""
    path = max(ctx.raw.glob("fwi_weather/site_*.json"))
    hourly = read_json(path)["hourly"]
    at = {datetime.fromisoformat(t): i for i, t in enumerate(hourly["time"])}
    stats, rows = Counter(), []
    for noon in sorted(t for t in at if t.hour == NOON_UTC):
        hours = [noon - timedelta(hours=h) for h in range(24)]
        rain = [hourly["precipitation"][at[h]] for h in hours if h in at]
        now = [hourly[k][at[noon]] for k in
               ("temperature_2m", "relative_humidity_2m", "wind_speed_10m")]
        if len(rain) < 24 or None in rain or None in now:
            stats["days_skipped_incomplete"] += 1
            continue
        rows.append({"date": f"{noon:%F}", "observed_utc": f"{noon:%FT%H:%M:%SZ}",
                     "temperature_c": now[0], "relative_humidity_pct": now[1],
                     "wind_speed_kmh": round(now[2] * 3.6, 1),
                     "rain_24h_mm": round(sum(rain), 2)})
    write_csv(ctx.out / "fwi_inputs_daily.csv", rows)
    stats["written"] = len(rows)
    return dict(stats)


def wind_row(when, speed, direction, gust):
    return {"time_utc": when, "wind_speed_ms": speed, "wind_direction_deg": direction,
            "wind_gust_ms": gust}


def clean_wind_openmeteo(ctx):
    """Hourly wind at site S (the first point of the first Open-Meteo file)."""
    first = read_json(next(ctx.raw.glob("open_meteo/*_000.json")))[0]
    h = first["hourly"]
    rows = [wind_row(f"{t}:00Z", s, d, g) for t, s, d, g in
            zip(h["time"], h["wind_speed_10m"], h["wind_direction_10m"],
                h["wind_gusts_10m"])]
    write_csv(ctx.out / "site_wind_openmeteo.csv", rows)
    return {"written": len(rows), "grid_latitude": first["latitude"],
            "grid_longitude": first["longitude"],
            "rows_with_gaps": sum(None in r.values() for r in rows)}


def clean_wind_hrrr(ctx):
    """Hourly HRRR wind at the grid point nearest site S, relative to true north."""
    import eccodes as ec
    rows, stats, nearest = [], Counter(), None
    for path in sorted(ctx.raw.glob("hrrr/*.grib2")):
        found = {}
        with path.open("rb") as fh:
            while (grib := ec.codes_grib_new_from_file(fh)) is not None:
                try:
                    if nearest is None:
                        if ec.codes_get(grib, "gridType") != "lambert":
                            raise ValueError("expected the HRRR Lambert grid")
                        point = ec.codes_grib_find_nearest(grib, SITE[0], SITE[1])[0]
                        cone = math.sin(math.radians(ec.codes_get(grib, "Latin1InDegrees")))
                        centre = ec.codes_get(grib, "LoVInDegrees")
                        angle = math.radians(cone * (point.lon % 360 - centre))
                        nearest = (point.index, angle, point.distance, point.lat, point.lon)
                    found[ec.codes_get(grib, "shortName")] = float(
                        ec.codes_get_double_element(grib, "values", nearest[0]))
                finally:
                    ec.codes_release(grib)
        if not {"10u", "10v", "gust"} <= found.keys():
            stats["files_missing_a_field"] += 1
            continue
        angle = nearest[1]
        u = math.cos(angle) * found["10u"] + math.sin(angle) * found["10v"]
        v = -math.sin(angle) * found["10u"] + math.cos(angle) * found["10v"]
        stamp = datetime.strptime(path.name[5:16], "%Y%m%d_%H")
        rows.append(wind_row(f"{stamp:%FT%H:%M:%SZ}", round(math.hypot(u, v), 2),
                             round((270 - math.degrees(math.atan2(v, u))) % 360, 1),
                             round(found["gust"], 2)))
    write_csv(ctx.out / "site_wind_hrrr.csv", rows)
    if rows:
        times = [datetime.fromisoformat(r["time_utc"][:-1]) for r in rows]
        stats["missing_hours"] = int((times[-1] - times[0]).total_seconds() // 3600
                                     + 1 - len(times))
        stats.update(written=len(rows))
    result = dict(stats)
    if nearest:
        result.update(grid_latitude=nearest[3], grid_longitude=nearest[4] % 360 - 360,
                      km_from_site=round(nearest[2], 2))
    return result


def clean_fuel_models(ctx):
    """Put the LANDFIRE tiles, each in its own projection, on one 30 m grid."""
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject as warp, transform_bounds

    tiles = []
    for z in sorted(ctx.raw.glob("landfire/*.zip")):
        member = next(m for m in zipfile.ZipFile(z).namelist() if m.endswith(".tif"))
        tiles.append(f"/vsizip/{z.resolve()}/{member}")
    if not tiles:
        raise FileNotFoundError("no LANDFIRE tiles")
    bounds = []
    for tile in tiles:
        with rasterio.open(tile) as src:
            bounds.append(transform_bounds(src.crs, AREA_CRS, *src.bounds))
    west = math.floor(min(b[0] for b in bounds) / 30) * 30
    south = math.floor(min(b[1] for b in bounds) / 30) * 30
    east = math.ceil(max(b[2] for b in bounds) / 30) * 30
    north = math.ceil(max(b[3] for b in bounds) / 30) * 30
    width, height = round((east - west) / 30), round((north - south) / 30)
    grid = from_origin(west, north, 30, 30)
    mosaic = np.full((height, width), -9999, dtype="int16")
    for tile in tiles:
        with rasterio.open(tile) as src:
            warp(rasterio.band(src, 1), mosaic, dst_transform=grid, dst_crs=AREA_CRS,
                 dst_nodata=-9999, resampling=Resampling.nearest,  # class codes
                 init_dest_nodata=False)

    outside = geometry_mask([mapping(reproject(ctx.event, TO_M))], mosaic.shape, grid)
    profile = dict(driver="GTiff", dtype="int16", count=1, width=width, height=height,
                   crs=AREA_CRS, transform=grid, nodata=-9999, compress="deflate")
    for name, data in (("fbfm40_box.tif", mosaic),
                       ("fbfm40_event.tif", np.where(outside, -9999, mosaic))):
        with rasterio.open(ctx.out / name, "w", **profile) as dst:
            dst.write(data.astype("int16"), 1)
    inside = mosaic[~outside]
    return {"tiles": len(tiles), "event_cells": int(inside.size),
            "event_cells_no_data": int((inside == -9999).sum()),
            "classes_in_event": sorted(int(v) for v in np.unique(inside))}


def clean_osm(ctx):
    """Roads, forests and protected areas within --buffer-km of event E."""
    import osmium
    area = reproject(reproject(ctx.event, TO_M).buffer(ctx.buffer_km * 1000), TO_DEG)
    near, (west, south, east, north) = prep(area), area.bounds
    keys = osmium.filter.KeyFilter("highway", "landuse", "natural", "boundary", "leisure")
    factory = osmium.geom.GeoJSONFactory()
    roads, land, stats = [], [], Counter()

    def kind(tags):
        if tags.get("landuse") == "forest" or tags.get("natural") == "wood":
            return "forest"
        if (tags.get("boundary") in ("protected_area", "national_park")
                or tags.get("leisure") == "nature_reserve"):
            return "protected_area"
        return None

    path = max(ctx.raw.glob("osm/*.osm.pbf"))
    for obj in osmium.FileProcessor(str(path)).with_areas(keys).with_filter(keys):
        is_road = obj.is_way() and "highway" in obj.tags
        category = kind(obj.tags) if obj.is_area() else None
        if not (is_road or category):
            continue
        try:
            text = (factory.create_linestring(obj) if is_road
                    else factory.create_multipolygon(obj))
        except RuntimeError:
            stats["dropped_broken_geometry"] += 1
            continue
        geom = shape(json.loads(text))
        a, b, c, d = geom.bounds
        if a > east or c < west or b > north or d < south:
            continue
        if not is_road:
            geom = repair(geom, stats)
        if geom is None or not near.intersects(geom):
            continue
        tags = obj.tags
        if is_road:
            roads.append(feature(geom, {
                "osm_id": f"way/{obj.id}", "highway": tags.get("highway"),
                "name": tags.get("name"), "ref": tags.get("ref"),
                "surface": tags.get("surface")}))
        else:
            source = "way" if obj.from_way() else "relation"
            land.append(feature(geom, {  # whole outline, so it is not cut off
                "osm_id": f"{source}/{obj.orig_id()}", "category": category,
                "name": tags.get("name"), "protect_class": tags.get("protect_class"),
                "operator": tags.get("operator"), "area_ha": hectares(geom)}))
    write_geojson(ctx.out / "osm_roads.geojson", roads)
    write_geojson(ctx.out / "osm_forests_protected.geojson", land)
    stats.update(roads=len(roads), forests_and_protected=len(land))
    return dict(stats, snapshot=path.name)


STEPS = {"fire_history": clean_fire_history, "protected_areas": clean_protected_areas,
         "nfmd": clean_nfmd, "dead_fuel": clean_dead_fuel, "fwi_inputs": clean_fwi_inputs,
         "wind_openmeteo": clean_wind_openmeteo, "wind_hrrr": clean_wind_hrrr,
         "fuel_models": clean_fuel_models, "osm": clean_osm}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="default: %(default)s")
    parser.add_argument("--event", default="ELEPHANT", help="default: %(default)s")
    parser.add_argument("--buffer-km", type=float, default=20,
                        help="OSM extract distance around E (default: %(default)s)")
    parser.add_argument("--only", nargs="+", choices=STEPS, default=list(STEPS))
    parser.add_argument("--inspect-only", action="store_true")
    args = parser.parse_args()

    tag = args.month.replace("-", "_")
    args.raw, processed = Path(f"california_wildfire_{tag}"), Path(f"processed_{tag}")
    args.out = processed / "phase2"
    if not args.raw.is_dir():
        sys.exit(f"Raw data folder not found: {args.raw}")
    reports = args.out / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    print("Inspecting...")
    inspect(args.raw, reports)
    if args.inspect_only:
        return

    perimeters = processed / "perimeters.geojson"
    if not perimeters.exists():
        sys.exit(f"Missing {perimeters}; run preprocessing/preprocess.py first.")
    matches = [shape(f["geometry"]) for f in read_json(perimeters)["features"]
               if str(f["properties"].get("attr_IncidentName")).upper() == args.event.upper()]
    if not matches:
        sys.exit(f"No perimeter named {args.event}.")
    args.event = unary_union(matches)

    summary_path = reports / "cleaning_summary.json"
    summary = read_json(summary_path) if summary_path.exists() else {}
    failed = []
    for name in args.only:
        print(f"Cleaning {name}...", flush=True)
        try:
            summary[name] = STEPS[name](args)
        except (StopIteration, ValueError, FileNotFoundError) as exc:
            summary[name] = {"error": str(exc) or "input file not found"}
            failed.append(name)
        print(f"  {summary[name]}", flush=True)
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if failed:
        sys.exit(f"Failed steps: {', '.join(failed)}")
    print(f"Done. Cleaned data and reports are in {args.out}")


if __name__ == "__main__":
    main()
