#!/usr/bin/env python3
"""Validate the knowledge graph against ontology/shapes, in batches.

    pip install pyshacl
    python3 mapping/validate.py

The small files are validated together. Weather and links are validated in
batches, with the types of the resources they refer to. Writes
knowledge_graph/validation_report.json and exits 1 if there is any violation.
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

import rdflib
from pyshacl import validate

SH = rdflib.Namespace("http://www.w3.org/ns/shacl#")
ENTITIES = ["fires", "hotspots", "stations", "facilities"]
LARGE = ["weather", "links"]
REFERENCE = re.compile(r"\b(?:fire|station|facility|hotspot):[A-Za-z0-9_-]+")


def turtle_blocks(path):
    """The prefix header and the resource blocks written by map_to_rdf.py."""
    header, body = path.read_text(encoding="utf-8").split("\n\n", 1)
    return header + "\n\n", [b + " .\n" for b in body.split(" .\n") if b.strip()]


def type_statement(block):
    """(resource, its rdf:type statement alone)."""
    first = re.sub(r"\s*[;.]\s*$", "", block.split("\n", 1)[0])
    return first.split(" ", 1)[0], first + " .\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--graph", type=Path, default=Path("knowledge_graph"))
    parser.add_argument("--ontology", type=Path, default=Path("ontology"))
    parser.add_argument("--batch", type=int, default=5000,
                        help="resources per batch (default: %(default)s)")
    args = parser.parse_args()

    shapes, base = rdflib.Graph(), rdflib.Graph()
    for path in sorted(args.ontology.glob("shapes/*.ttl")):
        shapes.parse(path)
    # Class hierarchy and code lists, needed for sh:class.
    for path in sorted(args.ontology.glob("modules/*.ttl")) + \
            sorted(args.ontology.glob("vocab/*.ttl")):
        base.parse(path)

    counts, examples = Counter(), {}

    def check(data, only=None):
        """Validate data; with only, ignore results about other resources."""
        _, report, _ = validate(data, shacl_graph=shapes)
        for result in report.subjects(rdflib.RDF.type, SH.ValidationResult):
            if only is not None and report.value(result, SH.focusNode) not in only:
                continue
            severity = str(report.value(result, SH.resultSeverity)).split("#")[1]
            path = report.value(result, SH.resultPath)
            message = report.value(result, SH.resultMessage)
            rule = str(report.value(result, SH.sourceConstraintComponent))
            key = (severity, str(path or "").split("#")[-1], rule.split("#")[1])
            counts[key] += 1
            examples.setdefault(key, {
                "focus": str(report.value(result, SH.focusNode)),
                "message": str(message)})

    data = rdflib.Graph() + base
    types = {}  # resource -> its "a ..." statement, for references from batches
    for name in ENTITIES:
        header, blocks = turtle_blocks(args.graph / f"{name}.ttl")
        data.parse(data=header + "".join(blocks), format="turtle")
        types.update(map(type_statement, blocks))
    print("Validating fires, hotspots, stations and facilities...", flush=True)
    check(data)

    for name in LARGE:
        header, blocks = turtle_blocks(args.graph / f"{name}.ttl")
        for start in range(0, len(blocks), args.batch):
            chunk = "".join(blocks[start:start + args.batch])
            stubs = "".join(types[r] for r in set(REFERENCE.findall(chunk))
                            if r in types)
            batch = rdflib.Graph().parse(data=header + chunk, format="turtle")
            only = set(batch.subjects(rdflib.RDF.type, None))
            batch.parse(data=header + stubs, format="turtle")
            for triple in base:
                batch.add(triple)
            # A referenced resource has only its type here, so results about it
            # are meaningless; it was validated in full above.
            check(batch, only)
            done = min(start + args.batch, len(blocks))
            print(f"  {name}: {done}/{len(blocks)}", flush=True)

    results = [{"severity": k[0], "property": k[1], "constraint": k[2],
                "count": n, "example": examples[k]}
               for k, n in counts.most_common()]
    violations = sum(r["count"] for r in results if r["severity"] == "Violation")
    (args.graph / "validation_report.json").write_text(
        json.dumps({"violations": violations, "results": results}, indent=2),
        encoding="utf-8")
    for r in results:
        print(f'{r["count"]:>8}  {r["severity"]:9} {r["property"]} '
              f'({r["constraint"]})')
    print(f"Violations: {violations}")
    sys.exit(1 if violations else 0)


if __name__ == "__main__":
    main()
