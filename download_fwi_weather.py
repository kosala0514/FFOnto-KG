#!/usr/bin/env python3
"""Download hourly weather at site S for calculating the FWI System codes.

FWI is not downloaded: it has to be calculated from noon (local standard time)
temperature, relative humidity, wind speed and the previous 24 hours of rain.
The moisture codes carry over from day to day, so the series starts in April to
give them time to settle before July. Values are modelled (Open-Meteo), times
are UTC and wind is in m/s (the FWI equations use km/h). Standard library only.

    python3 download_fwi_weather.py
"""

import argparse
import json
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://archive-api.open-meteo.com/v1/archive"
VARIABLES = "temperature_2m,relative_humidity_2m,wind_speed_10m,precipitation"
SITE = (39.72982, -120.12423)  # lat, lon


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--start", default="2026-04-01", help="default: %(default)s")
    parser.add_argument("--end", default="2026-08-01", help="default: %(default)s")
    parser.add_argument("--out", type=Path,
                        default=Path("california_wildfire_2026_07/fwi_weather"))
    args = parser.parse_args()

    query = urllib.parse.urlencode({
        "latitude": SITE[0], "longitude": SITE[1],
        "start_date": args.start, "end_date": args.end,
        "hourly": VARIABLES, "wind_speed_unit": "ms", "timezone": "UTC"})
    with urllib.request.urlopen(f"{API}?{query}", timeout=180) as resp:
        data = json.load(resp)

    hourly = data["hourly"]
    missing = {name: values.count(None) for name, values in hourly.items()}
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"site_{args.start}_{args.end}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    print(f"saved {len(hourly['time'])} hours to {path}; missing values: {missing}")


if __name__ == "__main__":
    main()
