#!/usr/bin/env python3
"""Map the cleaned data and links to FFOnto RDF triples (Turtle).

Reads processed_2026_07/ (from preprocess.py and link_to_fire.py) and writes one
.ttl file per source to knowledge_graph/. Standard library only.

    python3 mapping/map_to_rdf.py
    python3 mapping/map_to_rdf.py --overwrite

Load the output together with ontology/modules/ and ontology/vocab/.
"""

import argparse
import csv
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

DATA_NS = "http://purl.org/ffonto/data/"
TYPES = ["fire", "perimeter", "hotspot", "station", "obs", "facility", "link"]
PREFIXES = "".join(f"@prefix {t}: <{DATA_NS}{t}/> .\n" for t in TYPES) + """\
@prefix ffonto: <http://purl.org/ffonto#> .
@prefix ffv: <http://purl.org/ffonto/vocab#> .
@prefix geo: <http://www.opengis.net/ont/geosparql#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

"""

# Superclasses are written out so that queries work without a reasoner.
FIRE_CLASSES = {"WF": "ffonto:FireIncident, ffonto:Wildfire",
                "RX": "ffonto:FireIncident, ffonto:PrescribedBurn",
                "CX": "ffonto:FireIncident, ffonto:FireComplex"}
FACILITY_CLASSES = {
    "hospitals": ("ID", "Facility, VulnerableFacility, Hospital"),
    "public_schools": ("NCESID", "Facility, VulnerableFacility, School, PublicSchool"),
    "private_schools": ("NCESID", "Facility, VulnerableFacility, School, PrivateSchool"),
    "fire_stations": ("ID", "Facility, FireStation")}
SATELLITES = {"Terra": "Terra", "Aqua": "Aqua", "N": "SuomiNPP",
              "N20": "NOAA20", "N21": "NOAA21"}
CONFIDENCE = {"low": "ConfidenceLow", "nominal": "ConfidenceNominal",
              "high": "ConfidenceHigh"}
DAYNIGHT = {"D": "Day", "N": "Night"}
HOTSPOT_TYPES = {"0": "VegetationFire", "1": "ActiveVolcano",
                 "2": "StaticLandSource", "3": "OffshoreDetection"}
RELATIONS = {"inside": "Inside", "within_distance": "WithinDistance"}
ORIGINS = {"perimeter": "FromPerimeter", "incident_point": "FromIncidentPoint"}
BEHAVIORS = {"Minimal", "Moderate", "Active", "Extreme"}
WEATHER = {"temperature_c": "temperatureC",
           "relative_humidity_pct": "relativeHumidityPct",
           "wind_speed_ms": "windSpeedMs",
           "wind_direction_deg": "windDirectionDeg",
           "wind_gust_ms": "windGustMs", "precipitation_mm": "precipitationMm"}


# --- literals and terms; each returns None when there is nothing to say ---

def text(value):
    value = "" if value is None else str(value).strip()
    return json.dumps(value, ensure_ascii=False) if value else None


def decimal(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    out = f"{number:.10f}".rstrip("0")
    return out + "0" if out.endswith(".") else out


def integer(value):
    """A non-negative whole number; the sources use negatives for unknown."""
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return str(number) if number >= 0 else None


def datetime_(value):
    return f'"{value}"^^xsd:dateTime' if value else None


def concept(table, value):
    return f"ffv:{table[value]}" if value in table else None


def safe(value):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value))


def iri(kind, *parts):
    return f"{kind}:" + "_".join(safe(p) for p in parts)


def fire_id(value):
    return str(value or "").strip("{} ").upper()


def ring(points):
    return "(" + ", ".join(f"{x} {y}" for x, y, *_ in points) + ")"


def wkt(geometry):
    if not geometry:
        return None
    kind, c = geometry["type"], geometry["coordinates"]
    if kind == "Point":
        body = f"POINT({c[0]} {c[1]})"
    elif kind == "Polygon":
        body = "POLYGON(" + ", ".join(map(ring, c)) + ")"
    elif kind == "MultiPolygon":
        body = ("MULTIPOLYGON(" + ", ".join(
            "(" + ", ".join(map(ring, poly)) + ")" for poly in c) + ")")
    else:
        sys.exit(f"Unsupported geometry: {kind}")
    return f'[ a geo:Geometry ; geo:asWKT "{body}"^^geo:wktLiteral ]'


def point(lon, lat):
    lon, lat = decimal(lon), decimal(lat)
    if lon is None or lat is None:
        return None
    return wkt({"type": "Point", "coordinates": [lon, lat]})


class Writer:
    """Streams one Turtle file and counts what goes into it."""

    def __init__(self, path):
        self.path, self.subjects, self.triples = path, 0, 0

    def __enter__(self):
        self.tmp = self.path.with_suffix(".tmp")
        self.fh = self.tmp.open("w", encoding="utf-8")
        self.fh.write(PREFIXES)
        return self

    def __exit__(self, exc_type, *_):
        self.fh.close()
        if exc_type:
            self.tmp.unlink(missing_ok=True)
        else:
            self.tmp.replace(self.path)

    def add(self, subject, classes, pairs):
        pairs = [(p, o) for p, o in pairs if o is not None]
        lines = [f"{subject} a {classes}"] + [f"    {p} {o}" for p, o in pairs]
        self.fh.write(" ;\n".join(lines) + " .\n")
        self.subjects += 1
        self.triples += classes.count(",") + 1 + len(pairs)
        self.triples += sum(2 for p, _ in pairs if p == "geo:hasGeometry")


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as fh:
        yield from csv.DictReader(fh)


def features(path):
    return json.loads(path.read_text(encoding="utf-8"))["features"]


def containment_status(p):
    percent = decimal(p.get("PercentContained"))
    if p.get("FireOutDateTime_utc"):
        return "ffv:StatusOut"
    if p.get("ControlDateTime_utc"):
        return "ffv:StatusControlled"
    if p.get("ContainmentDateTime_utc") or (percent and float(percent) >= 100):
        return "ffv:StatusContained"
    # A blank record says nothing, so "not contained" needs a reported percent.
    return "ffv:StatusNotContained" if percent else None


def map_fires(data, w):
    perimeters = {fire_id(f["properties"].get("poly_IRWINID")): f
                  for f in features(data / "perimeters.geojson")}
    perimeters.pop("", None)
    incidents = {fire_id(f["properties"].get("IrwinID")): f
                 for f in features(data / "incidents.geojson")}
    incidents.pop("", None)
    # A perimeter without an incident record still needs its fire.
    for key in perimeters.keys() - incidents.keys():
        p = perimeters[key]["properties"]
        incidents[key] = {"geometry": None, "properties": {
            name: p.get(f"attr_{name}") for name in [
                "IncidentName", "IncidentTypeCategory", "POOCounty",
                "UniqueFireIdentifier", "FireDiscoveryDateTime_utc",
                "ContainmentDateTime_utc", "ControlDateTime_utc",
                "FireOutDateTime_utc", "IncidentSize_ha", "PercentContained",
                "FireBehaviorGeneral"]}}

    for key, feature in incidents.items():
        p = feature["properties"]
        behavior = p.get("FireBehaviorGeneral")
        w.add(iri("fire", key),
              FIRE_CLASSES.get(p.get("IncidentTypeCategory"), "ffonto:FireIncident"), [
            ("ffonto:identifier", text(key)),
            ("rdfs:label", text(p.get("IncidentName"))),
            ("ffonto:uniqueFireIdentifier", text(p.get("UniqueFireIdentifier"))),
            ("ffonto:county", text(p.get("POOCounty"))),
            ("ffonto:discoveredAt", datetime_(p.get("FireDiscoveryDateTime_utc"))),
            ("ffonto:containedAt", datetime_(p.get("ContainmentDateTime_utc"))),
            ("ffonto:controlledAt", datetime_(p.get("ControlDateTime_utc"))),
            ("ffonto:outAt", datetime_(p.get("FireOutDateTime_utc"))),
            ("ffonto:sizeHa", decimal(p.get("IncidentSize_ha"))),
            ("ffonto:percentContained", decimal(p.get("PercentContained"))),
            ("ffonto:fireBehavior",
             f"ffv:Behavior{behavior}" if behavior in BEHAVIORS else None),
            ("ffonto:containmentStatus", containment_status(p)),
            ("ffonto:hasPerimeter",
             iri("perimeter", key) if key in perimeters else None),
            ("geo:hasGeometry", wkt(feature.get("geometry"))),
            ("ffonto:fromSource", "ffv:SourceWFIGS")])

    for key, feature in perimeters.items():
        p = feature["properties"]
        repaired = p.get("geometry_repaired")
        w.add(iri("perimeter", key), "ffonto:FirePerimeter", [
            ("ffonto:areaHa", decimal(p.get("area_ha"))),
            ("ffonto:mappedAt", datetime_(p.get("poly_PolygonDateTime_utc"))),
            ("ffonto:geometryRepaired",
             None if repaired is None else str(bool(repaired)).lower()),
            ("geo:hasGeometry", wkt(feature.get("geometry"))),
            ("ffonto:fromSource", "ffv:SourceWFIGS")])
    return set(incidents)


def map_hotspots(data, w):
    for r in read_csv(data / "hotspots.csv"):
        satellite = concept(SATELLITES, r["satellite"])
        w.add(iri("hotspot", r["hotspot_id"]), "ffonto:ThermalHotspot", [
            ("ffonto:identifier", text(r["hotspot_id"])),
            ("ffonto:acquiredAt", datetime_(r["acquired_utc"])),
            ("ffonto:confidenceClass", concept(CONFIDENCE, r["confidence_class"])),
            ("ffonto:confidenceRaw", text(r["confidence_raw"])),
            ("ffonto:frpMW", decimal(r["frp_mw"])),
            ("ffonto:brightnessK",
             decimal(r["viirs_bright_ti4_k"] or r["modis_brightness_k"])),
            ("ffonto:scanKm", decimal(r["scan_km"])),
            ("ffonto:trackKm", decimal(r["track_km"])),
            ("ffonto:dayNight", concept(DAYNIGHT, r["daynight"])),
            ("ffonto:hotspotType", concept(HOTSPOT_TYPES, r["hotspot_type"])),
            ("ffonto:detectedBySatellite", satellite),
            ("ffonto:detectedByInstrument",
             f"ffv:{r['instrument']}" if r["instrument"] in ("MODIS", "VIIRS") else None),
            ("ffonto:usedMethod", "ffv:SatelliteMethod"),
            ("geo:hasGeometry", point(r["longitude"], r["latitude"])),
            ("ffonto:fromSource", "ffv:SourceFIRMS")])


def map_stations(data, w):
    for r in read_csv(data / "stations.csv"):
        w.add(iri("station", r["station_id"]), "ffonto:WeatherStation", [
            ("ffonto:identifier", text(r["station_id"])),
            ("rdfs:label", text(r["name"])),
            ("ffonto:elevationM", decimal(r["elevation_m"])),
            ("geo:hasGeometry", point(r["longitude"], r["latitude"])),
            ("ffonto:fromSource", "ffv:SourceGHCNh")])


def map_weather(data, w):
    for r in read_csv(data / "weather.csv"):
        values = [(f"ffonto:{prop}", decimal(r[column]))
                  for column, prop in WEATHER.items()]
        if all(v is None for _, v in values):
            continue  # a report with no weather variable says nothing
        stamp = re.sub(r"\D", "", r["observed_utc"])
        w.add(iri("obs", r["station_id"], stamp), "ffonto:WeatherObservation", [
            ("ffonto:observedByStation", iri("station", r["station_id"])),
            ("ffonto:observedAt", datetime_(r["observed_utc"])),
            *values,
            ("ffonto:usedMethod", "ffv:StationMethod"),
            ("ffonto:fromSource", "ffv:SourceGHCNh")])


def map_facilities(data, w):
    for kind, (id_field, classes) in FACILITY_CLASSES.items():
        names = ", ".join(f"ffonto:{c}" for c in classes.split(", "))
        for feature in features(data / f"{kind}.geojson"):
            p = feature["properties"]
            trauma = p.get("TRAUMA")
            w.add(iri("facility", kind, p[id_field]), names, [
                ("ffonto:identifier", text(p[id_field])),
                ("rdfs:label", text(p.get("NAME"))),
                ("ffonto:address", text(p.get("ADDRESS"))),
                ("ffonto:city", text(p.get("CITY"))),
                ("ffonto:county", text(p.get("COUNTY"))),
                ("ffonto:telephone", text(p.get("TELEPHONE"))),
                ("ffonto:beds",
                 integer(p.get("BEDS")) if kind == "hospitals" else None),
                ("ffonto:traumaLevel", text(trauma)),
                ("ffonto:enrollment",
                 integer(p.get("ENROLLMENT")) if "schools" in kind else None),
                ("geo:hasGeometry", wkt(feature["geometry"])),
                ("ffonto:fromSource", "ffv:SourceHIFLD")])


def link_pairs(r, fire, target, rank):
    return [("ffonto:referenceFeature", fire),
            ("ffonto:linkedFeature", target),
            ("ffonto:distanceKm", decimal(r["distance_km"])),
            ("ffonto:spatialRelation", concept(RELATIONS, r["relation"])),
            ("ffonto:distanceRank", integer(rank))]


def map_links(data, w, fires):
    def rows(name):
        for r in read_csv(data / f"links/{name}.csv"):
            if r["fire_id"] not in fires:
                sys.exit(f"{name}.csv names an unknown fire. Rerun link_to_fire.py.")
            yield r, iri("fire", r["fire_id"])

    for r, fire in rows("fire_facility"):
        target = iri("facility", r["facility_type"], r["facility_id"])
        w.add(iri("link", r["fire_id"], r["facility_type"], r["facility_id"]),
              "ffonto:ProximityLink",
              link_pairs(r, fire, target, r["rank_in_type"])
              + [("ffonto:measuredFrom", concept(ORIGINS, r["measured_from"]))])
    for r, fire in rows("fire_weather_station"):
        w.add(iri("link", r["fire_id"], "station", r["station_id"]),
              "ffonto:ProximityLink",
              link_pairs(r, fire, iri("station", r["station_id"]), r["rank"])
              + [("ffonto:measuredFrom", concept(ORIGINS, r["measured_from"]))])
    for r, fire in rows("fire_hotspot"):
        w.add(iri("link", r["fire_id"], "hotspot", r["hotspot_id"]),
              "ffonto:ProximityLink, ffonto:HotspotAssociation",
              link_pairs(r, fire, iri("hotspot", r["hotspot_id"]),
                         r["fire_rank_for_hotspot"])
              + [("ffonto:measuredFrom", "ffv:FromPerimeter"),
                 ("ffonto:afterContainment", r["after_containment"].lower())])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("processed_2026_07"),
                        help="cleaned data folder (default: %(default)s)")
    parser.add_argument("--out", type=Path, default=Path("knowledge_graph"),
                        help="output folder (default: %(default)s)")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace existing output files")
    args = parser.parse_args()
    if not (args.data / "links/fires.csv").exists():
        sys.exit(f"Run preprocess.py and link_to_fire.py first ({args.data}).")
    if args.out.exists() and any(args.out.glob("*.ttl")) and not args.overwrite:
        sys.exit(f"{args.out} already has Turtle files (use --overwrite).")
    args.out.mkdir(parents=True, exist_ok=True)

    summary = Counter()

    def run(name, mapper, *extra):
        with Writer(args.out / f"{name}.ttl") as w:
            result = mapper(args.data, w, *extra)
        summary[name] = w.triples
        print(f"{name}.ttl: {w.subjects} resources, {w.triples} triples")
        return result

    fires = run("fires", map_fires)
    run("hotspots", map_hotspots)
    run("stations", map_stations)
    run("weather", map_weather)
    run("facilities", map_facilities)
    run("links", map_links, fires)
    total = sum(summary.values())
    (args.out / "summary.json").write_text(
        json.dumps({"triples": dict(summary), "total": total}, indent=2),
        encoding="utf-8")
    print(f"Total: {total} triples in {args.out}")


if __name__ == "__main__":
    main()
