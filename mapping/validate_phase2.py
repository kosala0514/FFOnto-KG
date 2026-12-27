#!/usr/bin/env python3
"""Validate the Phase 2 graph against ontology/shapes.

    pip install pyshacl
    python3 mapping/validate_phase2.py

Fire E and its perimeter come from the Phase 1 graph; only their types are
read, and they are not re-validated here. Every other referenced resource must
be in the Phase 2 files. Writes knowledge_graph/phase2/validation_report.json
and exits 1 if there is any violation.
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

import rdflib
from pyshacl import validate

from validate import SH, turtle_blocks, type_statement

PHASE1_REFERENCE = re.compile(r"\b(?:fire|perimeter):[A-Za-z0-9_-]+")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, default=Path("knowledge_graph"))
    parser.add_argument("--ontology", type=Path, default=Path("ontology"))
    args = parser.parse_args()
    folder = args.graph / "phase2"
    files = sorted(folder.glob("*.ttl"))
    if not files:
        sys.exit(f"No Turtle files in {folder}. Run map_phase2_to_rdf.py first.")

    shapes, data = rdflib.Graph(), rdflib.Graph()
    for path in sorted(args.ontology.glob("shapes/*.ttl")):
        shapes.parse(path)
    for path in sorted(args.ontology.glob("modules/*.ttl")) + \
            sorted(args.ontology.glob("vocab/*.ttl")):
        data.parse(path)

    defined, referenced = set(), set()
    for path in files:
        header, blocks = turtle_blocks(path)
        defined.update(type_statement(b)[0] for b in blocks)
        referenced.update(PHASE1_REFERENCE.findall("".join(blocks)))
        data.parse(data=header + "".join(blocks), format="turtle")
    checked = set(data.subjects(rdflib.RDF.type, None))

    # Types of the Phase 1 resources that Phase 2 points to.
    header, blocks = turtle_blocks(args.graph / "fires.ttl")
    types = dict(map(type_statement, blocks))
    missing = sorted(referenced - defined - types.keys())
    stubs = "".join(types[r] for r in referenced - defined if r in types)
    if stubs:
        data.parse(data=header + stubs, format="turtle")

    print(f"Validating {len(defined)} resources...", flush=True)
    _, report, _ = validate(data, shacl_graph=shapes)
    counts, examples = Counter(), {}
    for result in report.subjects(rdflib.RDF.type, SH.ValidationResult):
        focus = report.value(result, SH.focusNode)
        if focus not in checked:
            continue  # a Phase 1 stub
        severity = str(report.value(result, SH.resultSeverity)).split("#")[1]
        path = str(report.value(result, SH.resultPath) or "").split("#")[-1]
        rule = str(report.value(result, SH.sourceConstraintComponent)).split("#")[1]
        key = (severity, path, rule)
        counts[key] += 1
        examples.setdefault(key, {
            "focus": str(focus),
            "message": str(report.value(result, SH.resultMessage))})

    results = [{"severity": k[0], "property": k[1], "constraint": k[2],
                "count": n, "example": examples[k]} for k, n in counts.most_common()]
    violations = sum(r["count"] for r in results if r["severity"] == "Violation")
    violations += len(missing)
    (folder / "validation_report.json").write_text(
        json.dumps({"violations": violations, "missing_references": missing,
                    "results": results}, indent=2), encoding="utf-8")
    for r in results:
        print(f'{r["count"]:>8}  {r["severity"]:9} {r["property"]} ({r["constraint"]})')
    if missing:
        print(f"{len(missing)} referenced resources are not defined, e.g. {missing[:3]}")
    print(f"Violations: {violations}")
    sys.exit(1 if violations else 0)


if __name__ == "__main__":
    main()
