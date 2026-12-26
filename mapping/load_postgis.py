#!/usr/bin/env python3
"""Store the FFOnto geometries in PostGIS, keyed by the IRIs used in the graph.

Reads processed_2026_07/ and fills five tables in schema "ffonto". Each geometry
is kept in WGS84 (geom) and California Albers, in metres (geom_3310). The
database is created if missing. Rerunning empties and refills these five tables
in one transaction, so a failed run changes nothing.

    pip install -r mapping/requirements-postgis.txt
    export PGPASSWORD=...          # if your server asks for one
    python3 mapping/load_postgis.py

Connects to localhost:5432. PGHOST, PGPORT and PGUSER override the defaults.
"""

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path

DATA_NS = "http://purl.org/ffonto/data/"

# table -> (columns before the geometry, key, geometry type)
TABLES = {
    "fire_incident": ("fire_id text, iri text NOT NULL, name text, type text, "
                      "county text, discovered_at timestamptz, "
                      "contained_at timestamptz, size_ha double precision",
                      "fire_id", "Point"),
    "fire_perimeter": ("fire_id text, iri text NOT NULL, name text, "
                       "area_ha double precision, mapped_at timestamptz",
                       "fire_id", "MultiPolygon"),
    "hotspot": ("hotspot_id text, iri text NOT NULL, acquired_at timestamptz, "
                "satellite text, instrument text, confidence_class text, "
                "frp_mw double precision, daynight text, hotspot_type smallint",
                "hotspot_id", "Point"),
    "weather_station": ("station_id text, iri text NOT NULL, name text, "
                        "elevation_m double precision", "station_id", "Point"),
    "facility": ("facility_type text, facility_id text, iri text NOT NULL, "
                 "name text, city text, county text",
                 "facility_type, facility_id", "Point"),
}
FACILITIES = {"hospitals": "ID", "public_schools": "NCESID",
              "private_schools": "NCESID", "fire_stations": "ID"}


def iri(kind, *parts):
    """The same IRI that map_to_rdf.py writes."""
    return DATA_NS + kind + "/" + "_".join(
        re.sub(r"[^A-Za-z0-9_-]", "_", str(p)) for p in parts)


def fire_id(value):
    return str(value or "").strip("{} ").upper()


def features(path):
    return json.loads(path.read_text(encoding="utf-8"))["features"]


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as fh:
        yield from csv.DictReader(fh)


def as_json(geometry):
    return json.dumps(geometry) if geometry else None


def point(row):
    if not (row["longitude"] and row["latitude"]):
        return None
    return as_json({"type": "Point", "coordinates": [float(row["longitude"]),
                                                    float(row["latitude"])]})


def incidents(data):
    for f in features(data / "incidents.geojson"):
        p = f["properties"]
        key = fire_id(p.get("IrwinID"))
        if key:
            yield (key, iri("fire", key), p.get("IncidentName"),
                   p.get("IncidentTypeCategory"), p.get("POOCounty"),
                   p.get("FireDiscoveryDateTime_utc"),
                   p.get("ContainmentDateTime_utc"), p.get("IncidentSize_ha"),
                   as_json(f.get("geometry")))


def perimeters(data):
    for f in features(data / "perimeters.geojson"):
        p = f["properties"]
        key = fire_id(p.get("poly_IRWINID"))
        if key:
            yield (key, iri("perimeter", key), p.get("attr_IncidentName"),
                   p.get("area_ha"), p.get("poly_PolygonDateTime_utc"),
                   as_json(f.get("geometry")))


def hotspots(data):
    for r in read_csv(data / "hotspots.csv"):
        yield (r["hotspot_id"], iri("hotspot", r["hotspot_id"]),
               r["acquired_utc"], r["satellite"], r["instrument"],
               r["confidence_class"] or None, r["frp_mw"] or None,
               r["daynight"] or None, r["hotspot_type"] or None, point(r))


def stations(data):
    for r in read_csv(data / "stations.csv"):
        yield (r["station_id"], iri("station", r["station_id"]), r["name"],
               r["elevation_m"] or None, point(r))


def facilities(data):
    for kind, id_field in FACILITIES.items():
        for f in features(data / f"{kind}.geojson"):
            p = f["properties"]
            yield (kind, p[id_field], iri("facility", kind, p[id_field]),
                   p.get("NAME"), p.get("CITY"), p.get("COUNTY"),
                   as_json(f.get("geometry")))


ROWS = {"fire_incident": incidents, "fire_perimeter": perimeters,
        "hotspot": hotspots, "weather_station": stations,
        "facility": facilities}


def create_database(psycopg, name):
    from psycopg import sql
    with psycopg.connect(dbname="postgres", autocommit=True) as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s",
                             (name,)).fetchone()
        if not found:
            print(f"Creating database '{name}'...")
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def load_table(cur, table, rows):
    columns, key, geometry = TABLES[table]
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS ffonto.{table} (
            {columns},
            geom geometry({geometry}, 4326),
            geom_3310 geometry({geometry}, 3310)
                GENERATED ALWAYS AS (ST_Transform(geom, 3310)) STORED,
            PRIMARY KEY ({key})
        )""")
    for column in ("geom", "geom_3310"):
        cur.execute(f"CREATE INDEX IF NOT EXISTS {table}_{column}_idx "
                    f"ON ffonto.{table} USING gist ({column})")
    cur.execute(f"TRUNCATE ffonto.{table}")

    names = [c.split()[0] for c in columns.split(", ")]
    value = "ST_Force2D(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))"
    if geometry == "MultiPolygon":
        value = f"ST_Multi({value})"
    cur.executemany(
        f"INSERT INTO ffonto.{table} ({', '.join(names)}, geom) "
        f"VALUES ({', '.join(['%s'] * len(names))}, {value})", rows)
    cur.execute(f"SELECT count(*), count(geom) FROM ffonto.{table}")
    total, with_geometry = cur.fetchone()
    print(f"  ffonto.{table}: {total} rows, {with_geometry} with geometry")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("processed_2026_07"),
                        help="cleaned data folder (default: %(default)s)")
    parser.add_argument("--database", default="ffonto",
                        help="default: %(default)s")
    args = parser.parse_args()
    if not (args.data / "perimeters.geojson").is_file():
        sys.exit(f"No cleaned data in {args.data}. Run preprocess.py first.")
    try:
        import psycopg
    except ImportError:
        sys.exit("Run: pip install -r mapping/requirements-postgis.txt")
    os.environ.setdefault("PGHOST", "localhost")

    try:
        create_database(psycopg, args.database)
        # The connection block commits on success and rolls back on any error.
        with psycopg.connect(dbname=args.database) as conn, conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            cur.execute("CREATE SCHEMA IF NOT EXISTS ffonto")
            for table, rows in ROWS.items():
                load_table(cur, table, rows(args.data))
    except psycopg.Error as exc:
        sys.exit(f"PostgreSQL error: {exc}")
    print(f"Done. Geometries are in database '{args.database}', schema ffonto.")


if __name__ == "__main__":
    main()
