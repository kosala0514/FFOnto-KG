#!/usr/bin/env python3
"""Map the Phase 2 data and links to FFOnto RDF (Turtle).

Reads processed_2026_07/phase2/ (from preprocess_phase2.py and link_phase2.py)
and writes one .ttl file per topic to knowledge_graph/phase2/. Fire E uses the
same IRI as in Phase 1. FWI is not mapped: it has not been calculated yet.

    python3 mapping/map_phase2_to_rdf.py
    python3 mapping/map_phase2_to_rdf.py --overwrite

Run from the project folder.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import map_to_rdf as p1
from map_to_rdf import (containment_status, datetime_, decimal, features, fire_id,
                        integer, iri, point, read_csv, text, wkt)

SITE = (39.72982, -120.12423)  # lat, lon
SITE_IRI = "site:S"
EXTRA = ["site", "area", "road", "landarea", "fuelsite", "species", "sample",
         "fuelcover", "deadfuel"]
p1.PREFIXES = ("".join(f"@prefix {t}: <{p1.DATA_NS}{t}/> .\n" for t in EXTRA)
               + p1.PREFIXES)


def boolean(value):
    return str(value).lower() == "true"


def geometry(g):
    """Phase 1 WKT, plus the line types that roads need."""
    if g and g["type"] in ("LineString", "MultiLineString"):
        lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        body = ", ".join(p1.ring(line) for line in lines)
        body = (f"LINESTRING{body}" if g["type"] == "LineString"
                else f"MULTILINESTRING({body})")
        return f'[ a geo:Geometry ; geo:asWKT "{body}"^^geo:wktLiteral ]'
    return wkt(g)


def by_key(path, key):
    return {key(f["properties"]): f for f in features(path)}


def link(w, ref, kind, key, target, distance, relation, origin, rank, extra=()):
    w.add(iri("link", ref.split(":", 1)[1], kind, key), "ffonto:ProximityLink", [
        ("ffonto:referenceFeature", ref), ("ffonto:linkedFeature", target),
        ("ffonto:distanceKm", decimal(distance)),
        ("ffonto:spatialRelation", f"ffv:{relation}"),
        ("ffonto:measuredFrom", f"ffv:{origin}"),
        ("ffonto:distanceRank", integer(rank)), *extra])


def map_site(ctx, w):
    w.add(SITE_IRI, "ffonto:Site", [
        ("rdfs:label", text("Site S")),
        ("geo:hasGeometry", point(SITE[1], SITE[0]))])


def map_fuel(ctx, w):
    for r in read_csv(ctx.data / "links/event_fuel_models.csv"):
        if not r["code"]:
            continue  # cells without data are not a fuel model
        if r["area"] == "event":
            area = iri("perimeter", ctx.event_id)
        else:
            area = iri("area", r["area"])
            if area not in ctx.areas:
                ctx.areas.add(area)
                w.add(area, "ffonto:Area", [("rdfs:label", text(r["area"]))])
        w.add(iri("fuelcover", r["area"], r["code"]), "ffonto:FuelCoverage", [
            ("ffonto:coverageOfArea", area),
            ("ffonto:hasFuelModel", f"ffv:Fuel{r['code']}"),
            ("ffonto:coverageAreaHa", decimal(r["area_ha"])),
            ("ffonto:coverageSharePct", decimal(r["share_pct"])),
            ("ffonto:fromSource", "ffv:SourceLANDFIRE")])


def map_wind(ctx, w):
    for name, source, tag in (("site_wind_hrrr", "SourceHRRR", "HRRR"),
                              ("site_wind_openmeteo", "SourceOpenMeteo", "OpenMeteo")):
        for r in read_csv(ctx.data / f"{name}.csv"):
            values = [(f"ffonto:{p1.WEATHER[c]}", decimal(r[c])) for c in
                      ("wind_speed_ms", "wind_direction_deg", "wind_gust_ms")]
            if all(v is None for _, v in values):
                continue
            stamp = "".join(c for c in r["time_utc"] if c.isdigit())
            w.add(iri("obs", "S", tag, stamp), "ffonto:WeatherObservation", [
                ("ffonto:atSite", SITE_IRI),
                ("ffonto:observedAt", datetime_(r["time_utc"])), *values,
                ("ffonto:usedMethod", "ffv:ModelMethod"),
                ("ffonto:fromSource", f"ffv:{source}")])


def map_dead_fuel(ctx, w):
    for r in read_csv(ctx.data / "links/event_dead_fuel_daily.csv"):
        for hours, column in ((100, "fm100_pct"), (1000, "fm1000_pct")):
            if not r[column]:
                continue
            w.add(iri("deadfuel", r["event_id"], r["date"], hours),
                  "ffonto:DeadFuelMoisture", [
                ("ffonto:estimatedFor", iri("fire", r["event_id"])),
                ("ffonto:validDate", f'"{r["date"]}"^^xsd:date'),
                ("ffonto:timeLagHours", str(hours)),
                ("ffonto:moisturePct", decimal(r[column])),
                ("ffonto:usedMethod", "ffv:ModelMethod"),
                ("ffonto:fromSource", "ffv:SourceGridMET")])


def map_fire_history(ctx, w):
    """Past fires, their perimeters and the links from site S."""
    calfire = by_key(ctx.data / "calfire_perimeters.geojson",
                     lambda p: str(p["source_id"]))
    points = by_key(ctx.data / "wfigs_incidents.geojson",
                    lambda p: fire_id(p.get("IrwinID")))
    areas = by_key(ctx.data / "wfigs_perimeters.geojson",
                   lambda p: fire_id(p.get("poly_IRWINID") or p.get("attr_IrwinID"))
                   or f"POLY{p['OBJECTID']}")
    rows = list(read_csv(ctx.data / "links/site_fire_history.csv"))
    ids = {(r["source"], r["record_id"]):
           (f"calfire-{r['record_id']}" if r["source"] == "CAL FIRE" else r["record_id"])
           for r in rows}

    for r in rows:
        key = ids[r["source"], r["record_id"]]
        fire, perimeter = iri("fire", key), None
        classes = p1.FIRE_CLASSES.get(r["type"], "ffonto:FireIncident")
        pairs = [("ffonto:identifier", text(key)), ("rdfs:label", text(r["name"])),
                 ("ffonto:fireYear", integer(r["year"])),
                 ("ffonto:sizeHa", decimal(r["area_ha"]))]
        if r["source"] == "CAL FIRE":
            classes = "ffonto:FireIncident, ffonto:Wildfire"  # wildland fire history
            shape_of = calfire[r["record_id"]]
            props, source = shape_of["properties"], "ffv:SourceCALFIRE"
            other = ids.get(("WFIGS", r["same_fire_record_id"]))
            if other:
                pairs.append(("ffonto:sameFireAs", iri("fire", other)))
        else:
            source = "ffv:SourceWFIGS"
            incident = points.get(r["record_id"])
            shape_of = areas.get(r["record_id"])
            props = shape_of["properties"] if shape_of else None
            attrs = (incident["properties"] if incident else
                     {k[5:]: v for k, v in props.items() if k.startswith("attr_")})
            pairs += [
                ("ffonto:county", text(attrs.get("POOCounty"))),
                ("ffonto:discoveredAt", datetime_(attrs.get("FireDiscoveryDateTime_utc"))),
                ("ffonto:containedAt", datetime_(attrs.get("ContainmentDateTime_utc"))),
                ("ffonto:controlledAt", datetime_(attrs.get("ControlDateTime_utc"))),
                ("ffonto:outAt", datetime_(attrs.get("FireOutDateTime_utc"))),
                ("ffonto:percentContained", decimal(attrs.get("PercentContained"))),
                ("ffonto:containmentStatus", containment_status(attrs))]
            if incident:
                pairs.append(("geo:hasGeometry", wkt(incident["geometry"])))
        if shape_of:
            perimeter = iri("perimeter", key)
            w.add(perimeter, "ffonto:FirePerimeter", [
                ("ffonto:areaHa", decimal(props.get("area_ha"))),
                ("geo:hasGeometry", wkt(shape_of["geometry"])),
                ("ffonto:fromSource", source)])
        w.add(fire, classes, pairs + [("ffonto:hasPerimeter", perimeter),
                                      ("ffonto:fromSource", source)])

    for rank, r in enumerate(sorted(rows, key=lambda r: float(r["distance_km"])), 1):
        key = ids[r["source"], r["record_id"]]
        link(w, SITE_IRI, "fire", key, iri("fire", key), r["distance_km"],
             "Inside" if float(r["distance_km"]) == 0 and r["measured_from"] == "perimeter"
             else "WithinDistance", "FromSite", rank)


def map_roads(ctx, w):
    roads = by_key(ctx.data / "osm_roads.geojson", lambda p: p["osm_id"])
    fire = iri("fire", ctx.event_id)
    for rank, r in enumerate(read_csv(ctx.data / "links/event_road.csv"), 1):
        road = iri("road", r["osm_id"])
        w.add(road, "ffonto:Road", [
            ("ffonto:identifier", text(r["osm_id"])), ("rdfs:label", text(r["name"])),
            ("ffonto:roadType", text(r["highway"])), ("ffonto:roadRef", text(r["ref"])),
            ("geo:hasGeometry", geometry(roads[r["osm_id"]]["geometry"])),
            ("ffonto:fromSource", "ffv:SourceOSM")])
        relation = ("Crosses" if boolean(r["crosses_perimeter"]) else
                    "Inside" if float(r["distance_km"]) == 0 else "WithinDistance")
        link(w, fire, "road", r["osm_id"], road, r["distance_km"], relation,
             "FromPerimeter", rank)


def map_land_areas(ctx, w):
    padus = by_key(ctx.data / "protected_areas_padus.geojson", lambda p: p["unit_id"])
    osm = by_key(ctx.data / "osm_forests_protected.geojson", lambda p: p["osm_id"])
    fire = iri("fire", ctx.event_id)
    rows = list(read_csv(ctx.data / "links/event_protected_area.csv"))
    linked = {r["area_id"] for r in rows if r["source"] == "PAD-US"}
    for rank, r in enumerate(rows, 1):
        official = r["source"] == "PAD-US"
        item = (padus if official else osm)[r["area_id"]]
        classes = ["LandArea"]
        if r["category"] == "forest":
            classes.append("Forest")
        else:
            classes.append("ProtectedArea")
            if official and r["category"] == "NF":  # national forest
                classes.append("Forest")
        area = iri("landarea", r["area_id"])
        w.add(area, ", ".join(f"ffonto:{c}" for c in classes), [
            ("ffonto:identifier", text(r["area_id"])), ("rdfs:label", text(r["name"])),
            ("ffonto:designationType", text(r["category"]) if official else None),
            ("ffonto:landAreaHa", decimal(item["properties"]["area_ha"])),
            ("ffonto:sameAreaAs", iri("landarea", r["same_area_as"])
             if r["same_area_as"] in linked else None),
            ("geo:hasGeometry", wkt(item["geometry"])),
            ("ffonto:fromSource", "ffv:SourcePADUS" if official else "ffv:SourceOSM")])
        inside = boolean(r["intersects_event"])
        link(w, fire, "landarea", r["area_id"], area, r["distance_km"],
             "Intersects" if inside else "WithinDistance", "FromPerimeter", rank,
             [("ffonto:overlapHa", decimal(r["overlap_ha"]))])


def map_live_fuel(ctx, w):
    samples = list(read_csv(ctx.data / "live_fuel_moisture.csv"))
    sites = {r["site_id"]: r for r in samples}
    for key, r in sites.items():
        w.add(iri("fuelsite", key), "ffonto:Site, ffonto:FuelSamplingSite", [
            ("ffonto:identifier", text(key)), ("rdfs:label", text(r["site_name"])),
            ("ffonto:elevationM", decimal(r["elevation_m"])),
            ("geo:hasGeometry", point(r["longitude"], r["latitude"])),
            ("ffonto:fromSource", "ffv:SourceNFMD")])
    for name in sorted({r["species"] for r in samples}):
        w.add(iri("species", name), "ffonto:Species", [("rdfs:label", text(name))])
    for r in samples:
        w.add(iri("sample", r["sample_id"]), "ffonto:LiveFuelMoisture", [
            ("ffonto:identifier", text(r["sample_id"])),
            ("ffonto:sampledAtSite", iri("fuelsite", r["site_id"])),
            ("ffonto:ofSpecies", iri("species", r["species"])),
            ("ffonto:sampledAt", datetime_(r["sampled_utc"])),
            ("ffonto:moisturePct", decimal(r["live_fuel_moisture_pct"])),
            ("ffonto:usedMethod", "ffv:SampleMethod"),
            ("ffonto:fromSource", "ffv:SourceNFMD")])
    for r in read_csv(ctx.data / "links/site_live_fuel_site.csv"):
        link(w, SITE_IRI, "fuelsite", r["site_id"], iri("fuelsite", r["site_id"]),
             r["km_from_site"], "WithinDistance", "FromSite", r["rank"])


MAPPERS = {"site": map_site, "fuel_models": map_fuel, "wind": map_wind,
           "dead_fuel": map_dead_fuel, "fire_history": map_fire_history,
           "roads": map_roads, "land_areas": map_land_areas, "live_fuel": map_live_fuel}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("processed_2026_07/phase2"),
                        help="default: %(default)s")
    parser.add_argument("--out", type=Path, default=Path("knowledge_graph/phase2"),
                        help="default: %(default)s")
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    summary_file = args.data / "links/link_summary.json"
    if not summary_file.exists():
        sys.exit(f"Run preprocess_phase2.py and link_phase2.py first ({args.data}).")
    if args.out.exists() and any(args.out.glob("*.ttl")) and not args.overwrite:
        sys.exit(f"{args.out} already has Turtle files (use --overwrite).")
    args.out.mkdir(parents=True, exist_ok=True)
    args.event_id = json.loads(summary_file.read_text(encoding="utf-8"))["event_id"]
    args.areas = set()

    summary = Counter()
    for name, mapper in MAPPERS.items():
        with p1.Writer(args.out / f"{name}.ttl") as w:
            mapper(args, w)
        summary[name] = w.triples
        print(f"{name}.ttl: {w.subjects} resources, {w.triples} triples")
    total = sum(summary.values())
    (args.out / "summary.json").write_text(
        json.dumps({"triples": dict(summary), "total": total}, indent=2),
        encoding="utf-8")
    print(f"Total: {total} triples in {args.out}")


if __name__ == "__main__":
    main()
