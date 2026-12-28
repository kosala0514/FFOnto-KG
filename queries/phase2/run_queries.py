#!/usr/bin/env python3
"""Run the Phase 2 competency queries against GraphDB and store the results.

Writes results/<query>.csv (every row) and results/summary.txt (row counts,
times and the first rows). Standard library only. Run from any folder.

    python3 queries/phase2/run_queries.py [repository]   # default ffonto-kg-phase-2
"""

import csv
import io
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
URL = "http://localhost:7200"


def run(repo, query):
    """The result rows as lists, header first."""
    data = urllib.parse.urlencode({"query": query}).encode()
    request = urllib.request.Request(f"{URL}/repositories/{repo}", data,
                                     {"Accept": "text/csv"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return list(csv.reader(io.StringIO(response.read().decode("utf-8"))))


def main():
    repo = sys.argv[1] if len(sys.argv) > 1 else "ffonto-kg-phase-2"
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    report = [f"Repository: {repo}",
              f"Run: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"]
    failed = False
    for path in sorted(HERE.glob("cq*.rq")):
        query = path.read_text(encoding="utf-8")
        question = query.split("\n", 1)[0].lstrip("# ")
        started = time.time()
        try:
            rows = run(repo, query)
        except (urllib.error.URLError, OSError) as exc:
            detail = exc.read().decode()[:500] if hasattr(exc, "read") else str(exc)
            report += ["", f"== {path.stem}: FAILED", detail]
            failed = True
            continue
        with (out / f"{path.stem}.csv").open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(rows)
        report += ["", f"== {path.stem}: {len(rows) - 1} rows in {time.time() - started:.1f} s",
                   question] + [" | ".join(row) for row in rows[:8]]
    text = "\n".join(report) + "\n"
    (out / "summary.txt").write_text(text, encoding="utf-8")
    print(text)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
