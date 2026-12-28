#!/usr/bin/env python3
"""Check the Phase 2 query answers against the processed data.

The expected values are worked out from processed_2026_07/phase2/, not from the
graph. There is no FWI data yet, so questions 4 and 6 are tested with made-up
values, loaded into a temporary named graph and removed afterwards.

    python3 queries/phase2/test_queries.py [repository]

Writes results/test_report.txt and exits 1 if a check fails.
"""

import csv
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(HERE), str(ROOT / "mapping")]
sys.dont_write_bytecode = True

from load_graphdb import GRAPH_NS, GraphDB  # noqa: E402
from run_queries import URL, run  # noqa: E402

DATA = ROOT / "processed_2026_07/phase2"
checks = []


def table(name):
    with (DATA / name).open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def answer(repo, name, replace=()):
    query = next(HERE.glob(f"{name}_*.rq")).read_text(encoding="utf-8")
    for old, new in replace:
        assert old in query, (name, old)
        query = query.replace(old, new)
    header, *rows = run(repo, query)
    return [dict(zip(header, row)) for row in rows]


def check(name, what, got, expected):
    checks.append((got == expected, name, what, got, expected))


def num(value, places=2):
    return round(float(value), places)


def data_checks(repo):
    got = answer(repo, "cq1")
    expected = {r["code"]: num(r["share_pct"]) for r in table("links/event_fuel_models.csv")}
    check("cq1", "shares per fuel model", {r["code"]: num(r["sharePct"]) for r in got}, expected)
    check("cq1", "shares add to 100", num(sum(float(r["sharePct"]) for r in got), 0), 100.0)

    got = {r["source"]: (num(r["speedMs"]), num(r["directionDeg"]), num(r["gustMs"]))
           for r in answer(repo, "cq2")}
    expected = {}
    for source, name in (("NOAA HRRR", "site_wind_hrrr"), ("Open-Meteo", "site_wind_openmeteo")):
        r = next(r for r in table(f"{name}.csv") if r["time_utc"] == "2026-07-16T00:00:00Z")
        expected[source] = (num(r["wind_speed_ms"]), num(r["wind_direction_deg"]),
                            num(r["wind_gust_ms"]))
    check("cq2", "wind at T, both sources", got, expected)

    last = table("links/event_dead_fuel_daily.csv")[-1]
    rows = answer(repo, "cq3")
    check("cq3", "one row per time-lag class", len(rows), 2)
    got = {(r["date"], r["timeLagHours"]): num(r["moisturePct"]) for r in rows}
    check("cq3", "latest day", got, {(last["date"], "100"): num(last["fm100_pct"]),
                                     (last["date"], "1000"): num(last["fm1000_pct"])})

    history = table("links/site_fire_history.csv")
    for radius, first, final in ((20, 2016, 2025), (50, 1950, 2025), (5, 2016, 2025)):
        got = {r["source"]: (int(r["fires"]), num(r["burnedHa"] or 0, 0)) for r in answer(
            repo, "cq5", [("20.0 2016 2025", f"{radius}.0 {first} {final}")])}
        expected = {}
        for source, label in (("CAL FIRE", "CAL FIRE historic perimeters"), ("WFIGS", "NIFC WFIGS")):
            rows = [r for r in history if r["source"] == source
                    and float(r["distance_km"]) <= radius and first <= int(r["year"]) <= final
                    and (source == "CAL FIRE" or r["type"] == "WF")]
            if rows:
                expected[label] = (len(rows), num(sum(float(r["area_ha"] or 0) for r in rows), 0))
        check("cq5", f"r={radius} km, {first}-{final}", got, expected)

    roads = table("links/event_road.csv")
    for radius in (0, 1, 20):
        got = answer(repo, "cq7", [(" 1.0) }", f" {radius}.0) }}")])
        expected = [r for r in roads if float(r["distance_km"]) <= radius]
        check("cq7", f"segments within {radius} km", len(got), len(expected))
        check("cq7", f"crossing within {radius} km", sum(r["relation"] == "crosses" for r in got),
              sum(r["crosses_perimeter"] == "True" for r in expected))

    samples = table("live_fuel_moisture.csv")
    for day in ("2026-08-01", "2026-07-10"):
        got = sorted((r["siteName"], r["sampledOn"], r["species"], num(r["moisturePct"]))
                     for r in answer(repo, "cq8", [('"2026-08-01"', f'"{day}"')]))
        latest = {}
        for r in sorted(samples, key=lambda r: r["sampled_utc"]):
            if r["sampled_utc"][:10] < day:
                latest[r["site_id"]] = (float(r["km_from_site"]), r["sampled_utc"][:10])
        nearest = sorted(latest, key=lambda s: latest[s][0])[:3]
        expected = sorted((r["site_name"], latest[r["site_id"]][1], r["species"],
                           num(r["live_fuel_moisture_pct"])) for r in samples
                          if r["site_id"] in nearest
                          and r["sampled_utc"][:10] == latest[r["site_id"]][1])
        check("cq8", f"3 nearest sites before {day}", got, expected)

    areas = table("links/event_protected_area.csv")
    linked = {r["area_id"] for r in areas if r["source"] == "PAD-US"}
    for radius in (0, 5, 20):
        got = answer(repo, "cq9", [(" 5.0) }", f" {radius}.0) }}")])
        expected = [r for r in areas if float(r["distance_km"]) <= radius
                    and r["same_area_as"] not in linked]
        check("cq9", f"areas within {radius} km",
              Counter(r["name"] for r in got), Counter(r["name"] for r in expected))


def fwi_checks(repo):
    """Test questions 4 and 6 on made-up values; the graph is removed after."""
    for name in ("cq4", "cq6"):
        check(name, "no FWI data in the graph yet", answer(repo, name), [])
    head = ("@prefix ffonto: <http://purl.org/ffonto#> .\n"
            "@prefix ffv: <http://purl.org/ffonto/vocab#> .\n"
            "@prefix site: <http://purl.org/ffonto/data/site/> .\n"
            "@prefix t: <urn:ffonto:test:> .\n"
            "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n")

    def record(key, kind, day, value, extra=""):
        return (f't:{key} a ffonto:FireWeatherIndexComponent, ffonto:{kind} ; '
                f'ffonto:atSite site:S ; ffonto:validDate "2026-07-{day:02d}"^^xsd:date ; '
                f'ffonto:indexValue {value:.1f}{extra} .\n')

    db, graph = GraphDB(URL), GRAPH_NS + "test/fwi"
    others = "".join(record(k, k, 16, v) for k, v in
                     (("FFMC", 90), ("DMC", 50), ("DC", 300), ("ISI", 8), ("BUI", 70)))
    series = {"rising": [10, 11, 12, 15, 18, 19, 20], "falling": [20, 19, 18, 15, 12, 11, 10],
              "stable": [15, 16, 15, 30, 16, 15, 16]}
    try:
        for trend, values in series.items():
            # An extreme value 8 days back must be ignored.
            text = head + others + record("old", "FWI", 8, 99) + "".join(
                record(f"f{day}", "FWI", day, v, " ; ffonto:dangerClass ffv:DangerHigh")
                for day, v in zip(range(10, 17), values))
            db.send("PUT", repo, graph, text.encode())
            got = answer(repo, "cq6")
            check("cq6", f"made-up {trend} series",
                  [(r["trend"], r["days"], r["endDate"]) for r in got],
                  [(trend, "7", "2026-07-16")])
            if trend == "rising":
                got = {r["component"]: (num(r["value"]), r["dangerClass"])
                       for r in answer(repo, "cq4")}
                check("cq4", "six values on D", got, {
                    "FFMC": (90, ""), "DMC": (50, ""), "DC": (300, ""), "ISI": (8, ""),
                    "BUI": (70, ""), "FWI": (20, "high")})
    finally:
        db.delete_graph(repo, graph)
    check("cq4", "test data removed", answer(repo, "cq4"), [])


def main():
    repo = sys.argv[1] if len(sys.argv) > 1 else "ffonto-kg-phase-2"
    data_checks(repo)
    for path in sorted(HERE.glob("cq*.rq")):
        name = path.name.split("_")[0]
        rows = [tuple(r.values()) for r in answer(repo, name)]
        check(name, "no repeated rows", len(rows) - len(set(rows)), 0)
    fwi_checks(repo)
    failed = [c for c in checks if not c[0]]
    lines = [f"Repository: {repo}", f"{len(checks) - len(failed)} of {len(checks)} checks passed"]
    for ok, name, what, got, expected in checks:
        lines.append(f"{'PASS' if ok else 'FAIL'}  {name}  {what}")
        if not ok:
            lines += [f"      got      {str(got)[:400]}", f"      expected {str(expected)[:400]}"]
    text = "\n".join(lines) + "\n"
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results/test_report.txt").write_text(text, encoding="utf-8")
    print(text)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
