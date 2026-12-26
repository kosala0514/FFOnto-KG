#!/usr/bin/env python3
"""Inspect and clean the California wildfire downloads. Raw files are only read.

Writes a field and gap report, then cleaned copies with UTC times, metric units,
repaired polygons and no duplicate records.

    pip install -r preprocessing/requirements.txt
    python3 preprocessing/preprocess.py --inspect-only   # reports only
    python3 preprocessing/preprocess.py                  # reports and cleaning

Run from the project folder, or pass --raw and --out.
"""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ACRE_HA = 0.40468564224
MISSING = {"", " ", "NOT AVAILABLE", "-999", "-999.0", "-999.9", -999, None}
AREA_CRS = "EPSG:3310"  # California Albers, equal area, metres

# GHCNh is already metric: rename so the unit is visible, and range-check.
WEATHER = {  # raw name: (clean name, lowest, highest)
    "temperature": ("temperature_c", -50, 60),
    "relative_humidity": ("relative_humidity_pct", 0, 100),
    "wind_speed": ("wind_speed_ms", 0, 100),
    "wind_direction": ("wind_direction_deg", 0, 360),
    "wind_gust": ("wind_gust_ms", 0, 120),
    "precipitation": ("precipitation_mm", 0, 500),
}


def text_time(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def to_utc(value):
    """Epoch milliseconds or ISO text to ISO 8601 UTC. Naive text is UTC."""
    if value in MISSING:
        return None
    try:
        if isinstance(value, (int, float)):
            return text_time(datetime.fromtimestamp(value / 1000, timezone.utc))
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return text_time(dt.astimezone(timezone.utc))


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_rows(path, delimiter=","):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        yield from csv.DictReader(fh, delimiter=delimiter, quoting=csv.QUOTE_NONE
                                  if delimiter == "|" else csv.QUOTE_MINIMAL)


def write_csv(path, rows, fields=None):
    fields = fields or (list(rows[0]) if rows else [])
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_geojson(path, features):
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}),
                    encoding="utf-8")


class Profile:
    """Per-field missing counts and examples for one dataset."""

    def __init__(self):
        self.rows = 0
        self.filled = Counter()
        self.example = {}
        self.distinct = defaultdict(set)

    def add(self, record):
        self.rows += 1
        for key, value in record.items():
            self.filled.setdefault(key, 0)
            if isinstance(value, (dict, list)):
                value = json.dumps(value)
            if value in MISSING:
                continue
            self.filled[key] += 1
            self.example.setdefault(key, str(value)[:80])
            if len(self.distinct[key]) < 1000:
                self.distinct[key].add(value)

    def table(self, dataset):
        for key, filled in self.filled.items():
            missing = self.rows - filled
            yield {"dataset": dataset, "field": key, "rows": self.rows,
                   "missing": missing,
                   "missing_pct": round(100 * missing / self.rows, 1),
                   "distinct_capped_1000": len(self.distinct[key]),
                   "example": self.example.get(key, "")}


def inspect(raw, reports, month):
    """Write field_profile.csv and weather_gaps.csv from the raw files."""
    table = []

    def profile(dataset, records):
        p = Profile()
        for record in records:
            p.add(record)
        if p.rows:
            table.extend(p.table(dataset))
        print(f"  {dataset}: {p.rows} records")

    for path in sorted(raw.glob("nasa_firms/*.csv")):
        profile(path.stem, read_rows(path))
    for path in sorted(raw.glob("nifc_wfigs/*.geojson")) + \
            sorted(raw.glob("hifld/*.geojson")):
        features = read_json(path)["features"]
        profile(path.stem, (f["properties"] for f in features))
        no_geom = sum(not f.get("geometry") for f in features)
        if no_geom:
            print(f"    {no_geom} without geometry")

    year, mon = map(int, month.split("-"))
    hours_in_month = ((datetime(year + mon // 12, mon % 12 + 1, 1)
                       - datetime(year, mon, 1)).days * 24)
    weather, gaps = Profile(), []
    for path in sorted(raw.glob("noaa_ghcnh/psv/*.psv")):
        times, present, station = [], Counter(), ""
        for row in read_rows(path, "|"):
            weather.add({k: row.get(k) for k in WEATHER})
            station = row.get("STATION", "")
            stamp = to_utc(row.get("DATE"))
            if stamp:
                times.append(stamp)
            present.update(k for k in WEATHER if row.get(k) not in MISSING)
        if not times:
            continue
        times.sort()
        parsed = [datetime.fromisoformat(t[:-1]) for t in times]
        longest = max(((b - a).total_seconds() / 3600
                       for a, b in zip(parsed, parsed[1:])), default=0)
        hours = len({t[:13] for t in times})
        gaps.append({"station": station, "rows": len(times), "first_utc": times[0],
                     "last_utc": times[-1], "longest_gap_h": round(longest, 1),
                     "hours_with_data": hours,
                     "hour_coverage_pct": round(100 * hours / hours_in_month, 1),
                     **{f"values_{k}": present[k] for k in WEATHER}})
    if weather.rows:
        table.extend(weather.table("ghcnh"))
    print(f"  ghcnh: {weather.rows} records from {len(gaps)} stations")
    write_csv(reports / "field_profile.csv", table)
    write_csv(reports / "weather_gaps.csv", gaps)


def clean_hotspots(raw, out):
    """Merge the FIRMS files. A duplicate is the same pixel from one satellite."""
    seen, rows, stats = set(), [], Counter()
    for path in sorted(raw.glob("nasa_firms/*.csv")):
        for r in read_rows(path):
            stats["read"] += 1
            clock = r["acq_time"].zfill(4)
            acquired = to_utc(f"{r['acq_date']}T{clock[:2]}:{clock[2:]}:00")
            lat, lon = number(r["latitude"]), number(r["longitude"])
            if acquired is None or lat is None or lon is None:
                stats["dropped_bad_time_or_location"] += 1
                continue
            key = (round(lat, 5), round(lon, 5), acquired,
                   r["satellite"], r["instrument"])
            if key in seen:
                stats["duplicates_removed"] += 1
                continue
            seen.add(key)
            conf = r["confidence"].strip()
            value = number(conf)
            if value is None:  # VIIRS letter classes
                level = {"l": "low", "n": "nominal", "h": "high"}.get(conf)
            else:  # MODIS percent, FIRMS class limits
                level = "low" if value < 30 else "nominal" if value < 80 else "high"
            rows.append({
                "latitude": lat, "longitude": lon, "acquired_utc": acquired,
                "satellite": r["satellite"], "instrument": r["instrument"],
                "confidence_raw": conf, "confidence_class": level,
                "frp_mw": number(r.get("frp")),
                # VIIRS and MODIS use different bands, so keep them apart.
                "viirs_bright_ti4_k": number(r.get("bright_ti4")),
                "viirs_bright_ti5_k": number(r.get("bright_ti5")),
                "modis_brightness_k": number(r.get("brightness")),
                "modis_bright_t31_k": number(r.get("bright_t31")),
                "scan_km": number(r.get("scan")), "track_km": number(r.get("track")),
                "daynight": r.get("daynight"), "hotspot_type": r.get("type"),
                "version": r.get("version")})
    rows.sort(key=lambda r: (r["acquired_utc"], r["latitude"], r["longitude"]))
    for i, row in enumerate(rows, 1):
        row["hotspot_id"] = f"HS{i:07d}"
    if rows:
        write_csv(out / "hotspots.csv", rows,
                  ["hotspot_id"] + [k for k in rows[0] if k != "hotspot_id"])
    stats["written"] = len(rows)
    return dict(stats)


def clean_nifc_properties(props):
    """Epoch times to UTC text, acres to hectares, drop degree-based sizes."""
    clean = {}
    for key, value in props.items():
        if key.startswith("Shape__"):
            continue  # measured in square degrees, so meaningless
        if value in MISSING or (isinstance(value, str) and not value.strip()):
            value = None
        if key.endswith("CostToDate"):  # money, despite "Date" in the name
            clean[key] = value
        elif "Date" in key or "TimePeriod" in key:
            clean[f"{key}_utc"] = to_utc(value)
        elif "Acres" in key or key.endswith("IncidentSize"):
            name = key.replace("GISAcres", "GISArea").replace("Acres", "Area")
            acres = number(value)
            clean[f"{name}_ha"] = None if acres is None else round(acres * ACRE_HA, 4)
        else:
            clean[key] = value.strip() if isinstance(value, str) else value
    return clean


def latest_per_key(features, key_field, modified_fields, stats):
    """Keep the most recently modified feature for each ID; keep those without."""
    best, unkeyed = {}, []
    for f in features:
        p = f["properties"]
        key = str(p.get(key_field) or "").strip("{} ").upper()
        if not key:
            unkeyed.append(f)
            continue
        stamp = max((p.get(m) or 0 for m in modified_fields), default=0)
        if key in best:
            stats["duplicates_removed"] += 1
        if key not in best or stamp > best[key][0]:
            best[key] = (stamp, f)
    stats["without_id"] = len(unkeyed)
    return [f for _, f in best.values()] + unkeyed


def clean_incidents(raw, out, reports, month):
    stats = Counter()
    features = read_json(raw / f"nifc_wfigs/incidents_ca_{month}.geojson")["features"]
    stats["read"] = len(features)
    features = latest_per_key(features, "IrwinID", ["ModifiedOnDateTime_dt"], stats)
    lookalikes = defaultdict(list)
    for f in features:
        f["properties"] = p = clean_nifc_properties(f["properties"])
        key = (str(p.get("IncidentName")).upper(), p.get("POOCounty"),
               str(p.get("FireDiscoveryDateTime_utc"))[:10])
        lookalikes[key].append(p.get("IrwinID"))
    # Different IDs may still be one fire. Report them for review, keep both.
    write_csv(reports / "possible_duplicate_incidents.csv",
              [{"name": k[0], "county": k[1], "discovery_date": k[2],
                "irwin_ids": " ".join(map(str, ids))}
               for k, ids in lookalikes.items() if len(ids) > 1])
    write_geojson(out / "incidents.geojson", features)
    stats["written"] = len(features)
    return dict(stats)


def polygon_parts(geom):
    """Return the polygons inside any geometry, discarding lines and points."""
    if geom.geom_type == "Polygon":
        return [] if geom.is_empty else [geom]
    return [p for g in getattr(geom, "geoms", []) for p in polygon_parts(g)]


def clean_perimeters(raw, out, month):
    from pyproj import Transformer
    import numpy as np  # installed with shapely
    from shapely import make_valid
    from shapely import transform
    from shapely.geometry import MultiPolygon, mapping, shape

    to_metres = Transformer.from_crs("EPSG:4326", AREA_CRS, always_xy=True).transform
    stats = Counter()
    features = read_json(raw / f"nifc_wfigs/perimeters_ca_{month}.geojson")["features"]
    stats["read"] = len(features)
    kept = [f for f in features if f["properties"].get("poly_DeleteThis") != "Yes"]
    stats["marked_for_deletion"] = len(features) - len(kept)
    kept = latest_per_key(kept, "poly_IRWINID", ["poly_DateCurrent"], stats)

    cleaned = []
    for f in kept:
        if not f.get("geometry"):
            stats["dropped_no_geometry"] += 1
            continue
        geom = shape(f["geometry"])
        repaired = not geom.is_valid
        if repaired:
            geom = make_valid(geom)
        parts = polygon_parts(geom)
        if not parts:
            stats["dropped_empty_after_repair"] += 1
            continue
        geom = parts[0] if len(parts) == 1 else MultiPolygon(parts)
        if not geom.is_valid:  # parts of a collection can still overlap
            geom = make_valid(geom)
        stats["repaired"] += repaired
        props = clean_nifc_properties(f["properties"])
        metres = transform(
            geom, lambda xy: np.column_stack(to_metres(xy[:, 0], xy[:, 1])))
        props["area_ha"] = round(metres.area / 10_000, 4)
        props["geometry_repaired"] = repaired
        cleaned.append({"type": "Feature", "properties": props,
                        "geometry": mapping(geom)})
    write_geojson(out / "perimeters.geojson", cleaned)
    stats["written"] = len(cleaned)
    return dict(stats)


def clean_weather(raw, out):
    """One row per station and timestamp; merge reports that share a time."""
    stats, stations = Counter(), []
    fields = ["station_id", "observed_utc"]
    for name, _, _ in WEATHER.values():
        fields += [name, f"{name}_quality", f"{name}_report_type"]

    with (out / "weather.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for path in sorted(raw.glob("noaa_ghcnh/psv/*.psv")):
            by_time, station = defaultdict(list), None
            for r in read_rows(path, "|"):
                stats["read"] += 1
                stamp = to_utc(r.get("DATE"))
                if not stamp:
                    stats["dropped_bad_time"] += 1
                    continue
                if station is None:
                    elevation = number(r.get("ELEVATION"))
                    station = {"station_id": r["STATION"],
                               "name": r.get("Station_name"),
                               "latitude": number(r.get("LATITUDE")),
                               "longitude": number(r.get("LONGITUDE")),
                               "elevation_m": None if r.get("ELEVATION") in MISSING
                               else elevation}
                    stations.append(station)
                by_time[stamp].append(r)

            for stamp in sorted(by_time):
                group = by_time[stamp]
                stats["rows_merged_or_duplicate"] += len(group) - 1
                group.sort(key=lambda r: sum(bool(r.get(k)) for k in WEATHER),
                           reverse=True)
                row = {"station_id": station["station_id"], "observed_utc": stamp}
                for raw_name, (name, low, high) in WEATHER.items():
                    for r in group:
                        if r.get(raw_name) in MISSING:
                            continue
                        value = number(r[raw_name])
                        if value is None or not low <= value <= high:
                            stats[f"invalid_{raw_name}"] += 1
                            continue
                        row[name] = value
                        row[f"{name}_quality"] = r.get(f"{raw_name}_Quality_Code")
                        row[f"{name}_report_type"] = r.get(f"{raw_name}_Report_Type")
                        break
                writer.writerow(row)
                stats["written"] += 1
    write_csv(out / "stations.csv", stations)
    stats["stations"] = len(stations)
    return dict(stats)


def clean_facilities(raw, out):
    result = {}
    id_fields = {"hospitals": "ID", "public_schools": "NCESID",
                 "private_schools": "NCESID", "fire_stations": "ID"}
    date_fields = {"SOURCEDATE", "SOURCE_DAT", "VAL_DATE", "CONTDATE", "GEODATE"}
    for name, id_field in id_fields.items():
        features = read_json(raw / f"hifld/{name}_ca.geojson")["features"]
        stats, seen, cleaned = Counter(read=len(features)), set(), []
        for f in features:
            props = {k: None if v in MISSING else
                     v.strip() if isinstance(v, str) else v
                     for k, v in f["properties"].items()}
            for key in date_fields & props.keys():
                props[f"{key}_utc"] = to_utc(props.pop(key))
            geom = f.get("geometry")
            if not geom or not geom.get("coordinates"):
                stats["dropped_no_geometry"] += 1
                continue
            lon, lat = geom["coordinates"][:2]
            if not (-125 <= lon <= -114 and 32 <= lat <= 43):
                stats["dropped_outside_california_bounds"] += 1
                continue
            key = props.get(id_field) or (props.get("NAME"), round(lat, 4),
                                          round(lon, 4))
            if key in seen:
                stats["duplicates_removed"] += 1
                continue
            seen.add(key)
            cleaned.append({"type": "Feature", "properties": props,
                            "geometry": geom})
        write_geojson(out / f"{name}.geojson", cleaned)
        stats["written"] = len(cleaned)
        result[name] = dict(stats)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="default: %(default)s")
    parser.add_argument("--raw", type=Path, help="downloaded data "
                        "(default: california_wildfire_YYYY_MM)")
    parser.add_argument("--out", type=Path, help="output folder "
                        "(default: processed_YYYY_MM)")
    parser.add_argument("--inspect-only", action="store_true",
                        help="write the reports without cleaning")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace an existing output folder's files")
    args = parser.parse_args()

    tag = args.month.replace("-", "_")
    raw = args.raw or Path(f"california_wildfire_{tag}")
    out = args.out or Path(f"processed_{tag}")
    if not raw.is_dir():
        sys.exit(f"Raw data folder not found: {raw}")
    if out.resolve().is_relative_to(raw.resolve()):
        sys.exit("The output folder must be outside the raw data folder.")
    if out.exists() and any(out.iterdir()) and not args.overwrite:
        sys.exit(f"{out} is not empty (use --overwrite or --out).")
    if not args.inspect_only:
        try:  # fail before doing any work
            import pyproj, shapely  # noqa: F401
        except ImportError as exc:
            sys.exit(f"{exc}. Run: pip install -r preprocessing/requirements.txt")

    reports = out / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    print("Inspecting...")
    inspect(raw, reports, args.month)
    if args.inspect_only:
        return

    summary = {}
    for name, step in [
            ("hotspots", lambda: clean_hotspots(raw, out)),
            ("incidents", lambda: clean_incidents(raw, out, reports, args.month)),
            ("perimeters", lambda: clean_perimeters(raw, out, args.month)),
            ("weather", lambda: clean_weather(raw, out)),
            ("facilities", lambda: clean_facilities(raw, out))]:
        print(f"Cleaning {name}...")
        summary[name] = step()
        print(f"  {summary[name]}")
    (reports / "cleaning_summary.json").write_text(json.dumps(summary, indent=2),
                                                   encoding="utf-8")
    print(f"Done. Cleaned data and reports are in {out}")


if __name__ == "__main__":
    main()
