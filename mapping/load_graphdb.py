#!/usr/bin/env python3
"""Load the FFOnto ontology, vocabulary and knowledge graph into GraphDB.

GraphDB must be running (default http://localhost:7200). A repository with
SHACL validation is created if it does not exist, so GraphDB rejects data that
breaks the shapes. Each file goes into its own named graph, which is replaced on
every run, so rerunning does not duplicate data. Standard library only. Run from
the project folder.

    python3 mapping/load_graphdb.py                     # Phase 1, then Phase 2
    python3 mapping/load_graphdb.py --reload-shapes     # after editing shapes

The Phase 2 files in knowledge_graph/phase2/ (from map_phase2_to_rdf.py) are
loaded after Phase 1, if that folder exists.

Two kinds of rule are left out of GraphDB and checked only by validate.py:
warnings, so that blank source fields do not block a load, and
sh:lessThanOrEquals (date order), which the SHACL engine does not list.
"""

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

GRAPH_NS = "http://purl.org/ffonto/graph/"
SHAPE_GRAPH = "http://rdf4j.org/schema/rdf4j#SHACLShapeGraph"

# Parents before the files that refer to them: each load is validated at once.
DATA_ORDER = ["fires", "hotspots", "stations", "facilities", "weather", "links"]
# Site S comes first: wind, fire history and fuel site links point to it. Phase 2
# also points to fire E, so Phase 1 must already be loaded.
PHASE2_ORDER = ["site", "fuel_models", "wind", "dead_fuel", "fire_history",
                "roads", "land_areas", "live_fuel"]
# Large files with no references inside the file, so safe to send in pieces.
SPLIT = {"weather", "links"}
BATCH = 20000  # resources per transaction

# A fire with nothing but its type, which the shapes must reject.
PROBE = """@prefix ffonto: <http://purl.org/ffonto#> .
<http://purl.org/ffonto/data/fire/shacl-probe> a ffonto:FireIncident .
"""

REPOSITORY_CONFIG = """\
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix rep: <http://www.openrdf.org/config/repository#> .
@prefix sr: <http://www.openrdf.org/config/repository/sail#> .
@prefix sail: <http://www.openrdf.org/config/sail#> .

[] a rep:Repository ;
    rep:repositoryID "{repo}" ;
    rdfs:label "FFOnto wildfire knowledge graph" ;
    rep:repositoryImpl [
        rep:repositoryType "graphdb:SailRepository" ;
        sr:sailImpl [
            sail:sailType "rdf4j:ShaclSail" ;
            <http://rdf4j.org/config/sail/shacl#validationEnabled> true ;
            # Both off to save memory and avoid deadlocks on large loads.
            <http://rdf4j.org/config/sail/shacl#parallelValidation> false ;
            <http://rdf4j.org/config/sail/shacl#cacheSelectNodes> false ;
            sail:delegate [
                sail:sailType "graphdb:Sail" ;
                <http://www.ontotext.com/config/graphdb#ruleset> "rdfsplus-optimized"
            ]
        ]
    ] .
"""

class GraphDB:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.headers = {}
        user = os.environ.get("GRAPHDB_USER")
        if user:  # only needed when GraphDB security is on
            pair = f"{user}:{os.environ.get('GRAPHDB_PASSWORD', '')}"
            self.headers["Authorization"] = (
                "Basic " + base64.b64encode(pair.encode()).decode())

    def request(self, method, path, body=None, headers=None, rejectable=False):
        """Return the response text; exit on failure.

        With rejectable, a SHACL rejection returns None instead.
        """
        request = urllib.request.Request(
            self.url + path, data=body, method=method,
            headers={**self.headers, **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=3600) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:4000]
            if rejectable and re.search("shacl|ValidationReport|ValidationException",
                                        detail, re.IGNORECASE):
                return None
            sys.exit(f"{method} {path} failed: {exc.code} {exc.reason}\n{detail}")
        except OSError as exc:
            sys.exit(f"Cannot reach GraphDB at {self.url}: {exc}")

    def repository_exists(self, repo):
        found = json.loads(self.request(
            "GET", "/rest/repositories", headers={"Accept": "application/json"}))
        return any(r.get("id") == repo for r in found)

    def create_repository(self, repo):
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="config"; '
                'filename="repo-config.ttl"\r\n'
                "Content-Type: text/turtle\r\n\r\n"
                f"{REPOSITORY_CONFIG.format(repo=repo)}\r\n"
                f"--{boundary}--\r\n").encode()
        self.request("POST", "/rest/repositories", body, {
            "Content-Type": f"multipart/form-data; boundary={boundary}"})

    @staticmethod
    def context(graph):
        # GraphDB wants the angle brackets, URL-encoded with the IRI.
        return "context=" + urllib.parse.quote(f"<{graph}>", safe="")

    def statements(self, repo, graph):
        return f"/repositories/{repo}/statements?{self.context(graph)}"

    def send(self, method, repo, graph, data, rejectable=False):
        """PUT replaces the graph, POST adds to it."""
        return self.request(method, self.statements(repo, graph), data,
                            {"Content-Type": "text/turtle"}, rejectable)

    def delete_graph(self, repo, graph):
        self.request("DELETE", self.statements(repo, graph))

    def enforces_shapes(self, repo):
        graph = GRAPH_NS + "shacl-probe"
        if self.send("PUT", repo, graph, PROBE.encode(), rejectable=True) is None:
            return True
        self.delete_graph(repo, graph)  # it was accepted, so remove it
        return False

    def size(self, repo, graph):
        return int(self.request(
            "GET", f"/repositories/{repo}/size?{self.context(graph)}"))


def files_to_load(ontology, data):
    """(named graph, file) pairs: ontology first, then vocabulary, then data."""
    pairs = [("ontology/ffonto", ontology / "ffonto.ttl")]
    pairs += [(f"module/{p.stem}", p)
              for p in sorted(ontology.glob("modules/*.ttl"))]
    pairs += [("vocab", ontology / "vocab/ffonto-vocab.ttl")]
    pairs += [(f"data/{name}", data / f"{name}.ttl") for name in DATA_ORDER]
    if (data / "phase2").is_dir():
        pairs += [(f"data/phase2/{name}", data / "phase2" / f"{name}.ttl")
                  for name in PHASE2_ORDER]
    return [(GRAPH_NS + name, path) for name, path in pairs]


def graphdb_shapes(ontology):
    """The shape files as one document, without the rules GraphDB cannot take."""
    texts = [p.read_text(encoding="utf-8")
             for p in sorted(ontology.glob("shapes/*.ttl"))]
    if not texts:
        sys.exit(f"No shapes in {ontology / 'shapes'}.")
    lines = "\n".join(texts).split("\n")
    skip = ("sh:severity sh:Warning", "sh:lessThanOrEquals")
    kept = [line for line in lines
            if not (any(word in line for word in skip) and line.endswith(" ;"))]
    if any(word in line for word in skip for line in kept):
        sys.exit("A warning or date-order rule ends a shape; move it up a line.")
    return "\n".join(kept).encode()


def chunks(path):
    """A large Turtle file as documents of BATCH resources each."""
    header, body = path.read_text(encoding="utf-8").split("\n\n", 1)
    blocks = [b for b in body.split(" .\n") if b.strip()]
    for start in range(0, len(blocks), BATCH):
        yield (header + "\n\n" + " .\n".join(blocks[start:start + BATCH])
               + " .\n").encode()


def load(db, repo, graph, path):
    if path.stem not in SPLIT:
        db.send("PUT", repo, graph, path.read_bytes())
        return
    for i, chunk in enumerate(chunks(path)):
        db.send("PUT" if i == 0 else "POST", repo, graph, chunk)
        print(f"  batch {i + 1}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://localhost:7200",
                        help="default: %(default)s")
    parser.add_argument("--repository", default="ffonto",
                        help="default: %(default)s")
    parser.add_argument("--ontology", type=Path, default=Path("ontology"))
    parser.add_argument("--data", type=Path, default=Path("knowledge_graph"))
    parser.add_argument("--reload-shapes", action="store_true",
                        help="replace the shapes; revalidates all stored data")
    args = parser.parse_args()
    if not args.repository.replace("-", "").replace("_", "").isalnum():
        sys.exit("Repository ID may hold only letters, digits, - and _.")

    pairs = files_to_load(args.ontology, args.data)
    missing = [str(p) for _, p in pairs if not p.is_file()]
    if missing:
        sys.exit(f"Missing files: {missing}. "
                 "Run from the project folder after map_to_rdf.py.")

    db = GraphDB(args.url)
    if db.repository_exists(args.repository):
        print(f"Using existing repository '{args.repository}'")
    else:
        print(f"Creating repository '{args.repository}'...")
        db.create_repository(args.repository)

    shapes = graphdb_shapes(args.ontology)
    if args.reload_shapes or not db.enforces_shapes(args.repository):
        print("Loading SHACL shapes...", flush=True)
        db.delete_graph(args.repository, SHAPE_GRAPH)
        db.send("PUT", args.repository, SHAPE_GRAPH, shapes)
        if not db.enforces_shapes(args.repository):
            sys.exit(
                "GraphDB accepted an invalid record, so SHACL is not active.\n"
                "In the Workbench, create a repository with 'Enable SHACL "
                "validation' ticked,\nthen rerun with --repository <its ID>.")
    print("SHACL validation is active.")

    # Triple counts written by the mapping scripts, to check each data graph.
    expected = {}
    for folder in (args.data, args.data / "phase2"):
        summary = folder / "summary.json"
        if summary.is_file():
            counts = json.loads(summary.read_text(encoding="utf-8"))["triples"]
            expected.update({folder / f"{k}.ttl": v for k, v in counts.items()})
    mismatched = []
    for graph, path in pairs:
        print(f"Loading {path}...", flush=True)
        load(db, args.repository, graph, path)
        stored = db.size(args.repository, graph)
        want = expected.get(path)
        print(f"  {stored} triples" + (f" (expected {want})" if want else ""))
        if want and stored != want:
            mismatched.append(path.name)

    if mismatched:
        sys.exit(f"Triple counts differ for: {', '.join(mismatched)}")
    print(f"Done. Open {db.url} and select repository '{args.repository}'.")


if __name__ == "__main__":
    main()
