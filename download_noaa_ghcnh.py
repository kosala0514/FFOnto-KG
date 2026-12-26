#!/usr/bin/env python3
"""Download hourly station weather for California from NOAA GHCNh as PSV.

NOAA publishes one file per station per year. Each is streamed and only the rows
for the requested month are kept. No key is needed; standard library only.

    python3 download_noaa_ghcnh.py                    # July 2026, Pacific time
    python3 download_noaa_ghcnh.py --utc              # July 2026, UTC
    python3 download_noaa_ghcnh.py --stations USW00023179

Rerunning the same command skips finished stations, so it resumes a partial run.
"""

import argparse
import http.client
import io
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://www.ncei.noaa.gov/oa/global-historical-climatology-network/hourly"


def with_retries(action, retries=4):
    """Run a network action, retrying on errors. A 404 is not retried."""
    for attempt in range(1, retries + 1):
        try:
            return action()
        except (OSError, http.client.HTTPException) as exc:
            missing = isinstance(exc, urllib.error.HTTPError) and exc.code == 404
            if missing or attempt == retries:
                raise
            time.sleep(2 ** attempt)


def california_stations():
    """Return the US stations marked CA in the fixed-width station list."""
    def get():
        with urllib.request.urlopen(f"{BASE}/doc/ghcnh-station-list.txt", timeout=120) as r:
            return r.read().decode("utf-8", errors="replace")

    return [line for line in with_retries(get).splitlines()
            if line.startswith("US") and line[38:40] == "CA"]


def download_station(station, start, end, path):
    """Save one station's rows with start <= DATE < end. Return the row count."""
    tmp = path.with_suffix(".tmp")

    def get():
        count = 0
        with tmp.open("w", encoding="utf-8", newline="") as out:
            # A Pacific-time December ends in the next year's file.
            for year in range(int(start[:4]), int(end[:4]) + 1):
                if f"{year}-01-01T00:00:00" >= end:
                    break
                url = f"{BASE}/access/by-year/{year}/psv/GHCNh_{station}_{year}.psv"
                with urllib.request.urlopen(url, timeout=120) as resp:
                    lines = io.TextIOWrapper(resp, encoding="utf-8", newline="")
                    header = next(lines)
                    col = header.rstrip("\r\n").split("|").index("DATE")
                    if out.tell() == 0:
                        out.write(header)
                    for line in lines:
                        # ISO timestamps in UTC compare correctly as text.
                        if start <= line.split("|", col + 1)[col] < end:
                            out.write(line)
                            count += 1
                    # A dropped connection can otherwise look like end of file.
                    if resp.length:
                        raise http.client.IncompleteRead(b"", resp.length)
        return count

    try:
        count = with_retries(get)
        if count:
            tmp.replace(path)
        return count
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--month", default="2026-07", help="YYYY-MM (default: %(default)s)")
    parser.add_argument("--utc", action="store_true",
                        help="use the UTC month instead of Pacific time")
    parser.add_argument("--stations", nargs="+", help="station IDs (default: all in CA)")
    parser.add_argument("--out", type=Path, help="output folder "
                        "(default: california_wildfire_YYYY_MM/noaa_ghcnh)")
    parser.add_argument("--workers", type=int, default=4,
                        help="parallel downloads (default: %(default)s)")
    parser.add_argument("--overwrite", action="store_true",
                        help="download again even if the file exists")
    args = parser.parse_args()

    tz = timezone.utc if args.utc else ZoneInfo("America/Los_Angeles")
    first = datetime.strptime(args.month, "%Y-%m").replace(tzinfo=tz)
    after = (first + timedelta(days=32)).replace(day=1)
    start, end = (t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                  for t in (first, after))

    out = args.out or Path(f"california_wildfire_{args.month.replace('-', '_')}") / "noaa_ghcnh"
    psv = out / "psv"
    psv.mkdir(parents=True, exist_ok=True)

    listed = california_stations()
    (out / "stations_ca.txt").write_text("\n".join(listed) + "\n", encoding="utf-8")
    ids = args.stations or [line[:11] for line in listed]
    paths = {s: psv / f"GHCNh_{s}_{args.month}.psv" for s in ids}
    todo = [s for s in ids if args.overwrite or not paths[s].exists()]
    print(f"{len(ids)} stations, {len(ids) - len(todo)} already downloaded")

    saved, empty, failed = 0, 0, []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(download_station, s, start, end, paths[s]): s for s in todo}
        for n, job in enumerate(as_completed(jobs), 1):
            station = jobs[job]
            try:
                count = job.result()
                message = f"{count} rows" if count else "no rows this month"
                saved += bool(count)
                empty += not count
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    message = "no file for this year"
                    empty += 1
                else:
                    message = f"FAILED: {exc}"
                    failed.append(station)
            except Exception as exc:  # report it and carry on with the others
                message = f"FAILED: {exc}"
                failed.append(station)
            print(f"[{n}/{len(todo)}] {station}: {message}")

    print(f"Saved {saved} stations to {psv}; {empty} had no data.")
    if failed:
        sys.exit(f"{len(failed)} failed; rerun to retry: {' '.join(failed)}")


if __name__ == "__main__":
    main()
