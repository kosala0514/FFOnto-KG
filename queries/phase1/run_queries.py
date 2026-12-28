#!/usr/bin/env python3
"""Run every .rq file in this folder against GraphDB and print the first rows.

    python3 queries/run_queries.py [repository]      # default ffonto-kg-v3
"""
import sys, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path

repo = sys.argv[1] if len(sys.argv) > 1 else "ffonto-kg-v3"
url = f"http://localhost:7200/repositories/{repo}"
for path in sorted(Path(__file__).parent.glob("*.rq")):
    data = urllib.parse.urlencode({"query": path.read_text(encoding="utf-8")}).encode()
    started = time.time()
    try:
        request = urllib.request.Request(url, data, {"Accept": "text/tab-separated-values"})
        with urllib.request.urlopen(request, timeout=600) as response:
            lines = response.read().decode().splitlines()
    except urllib.error.HTTPError as exc:
        print(f"\n== {path.name}: FAILED {exc.code} {exc.read().decode()[:800]}")
        continue
    print(f"\n== {path.name}: {len(lines) - 1} rows in {time.time() - started:.1f} s")
    print("\n".join(lines[:7]))
