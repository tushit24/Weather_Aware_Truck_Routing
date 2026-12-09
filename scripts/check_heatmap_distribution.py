"""One-off live script checking /api/heatmap risk distribution for Denver -> Salt Lake City."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"

load_dotenv(REPO_ROOT / ".env")
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.test import Client  # noqa: E402
from trips.services.geocoding import Place  # noqa: E402
from trips.services.risk import assess_checkpoint  # noqa: E402
from trips.services.weather import get_cached_weather_at  # noqa: E402


def _print_point_details(
    title: str,
    data: dict,
    start_dt: datetime,
    load_lb: float,
    min_level: int,
) -> None:
    print(f"\n{title}")
    found = None
    for hour_idx, frame in enumerate(data["frames"]):
        for pt_idx, level in enumerate(frame):
            if level is not None and level >= min_level:
                found = (hour_idx, pt_idx, level)
                break
        if found is not None:
            break

    if found is None:
        print(f"  No points with risk >= {min_level} found in the 0-48h window.")
        return

    hour_idx, pt_idx, heatmap_level = found
    lat, lng = data["points"][pt_idx]
    frame_dt = start_dt + timedelta(hours=hour_idx)
    cached_weather, beyond = get_cached_weather_at(Place(lat=lat, lng=lng), frame_dt)
    if cached_weather is None:
        raise RuntimeError("Expected cached weather entry for selected heatmap point.")

    recomputed = assess_checkpoint(
        wind_mph=cached_weather.wind_mph,
        rain_in_hr=cached_weather.rain_in_hr,
        snow_in_hr=cached_weather.snow_in_hr,
        load_lb=load_lb,
    )
    print(f"  Point index: {pt_idx} | lat={lat}, lng={lng}")
    print(f"  Hour: {hour_idx} ({frame_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}, beyond_horizon={beyond})")
    print(
        f"  Stored weather: wind={cached_weather.wind_mph:.2f} mph, "
        f"rain={cached_weather.rain_in_hr:.3f} in/hr, "
        f"snow={cached_weather.snow_in_hr:.3f} in/hr"
    )
    print(
        f"  Base wind level: {int(recomputed.base_wind)} ({recomputed.base_wind.label}) | "
        f"Final level: {heatmap_level} ({recomputed.level.label}) | "
        f"assess_checkpoint={int(recomputed.level)} ({recomputed.level.label}) | "
        f"matches={heatmap_level == int(recomputed.level)}"
    )
    print(f"  Reasons: {recomputed.reasons}")


def run_check(load_lb: float, departure_iso: str) -> None:
    client = Client()
    response = client.post(
        "/api/heatmap",
        data={
            "origin": "Denver, CO",
            "destination": "Salt Lake City, UT",
            "departure": departure_iso,
            "load_lb": load_lb,
        },
        content_type="application/json",
        HTTP_ACCEPT_ENCODING="gzip",
        HTTP_HOST="localhost",
    )
    if response.status_code != 200:
        raise RuntimeError(f"/api/heatmap returned {response.status_code}: {response.content!r}")

    gzipped_bytes = len(response.content)
    raw_bytes_data = (
        gzip.decompress(response.content)
        if response.get("Content-Encoding") == "gzip"
        else response.content
    )
    raw_bytes = len(raw_bytes_data)
    data = json.loads(raw_bytes_data.decode("utf-8"))

    print(f"=== Denver, CO -> Salt Lake City, UT Heatmap (load_lb={load_lb:g}) ===")
    print(f"Departure: {departure_iso} | start_time: {data['start_time']}")
    print(f"Points: {data['point_count']} | Hours: {data['hours']} | Warnings: {data['warnings']}")

    print("\n(1) Risk level counts (0-4) at hours 0, 12, 24, 36, 48:")
    for hour in (0, 12, 24, 36, 48):
        counts = Counter(data["frames"][hour])
        formatted = ", ".join(f"{lvl}:{counts.get(lvl, 0)}" for lvl in range(5))
        print(f"  Hour {hour:2d}: {formatted}")

    print("\n(2) Payload size:")
    print(f"  Raw JSON:     {raw_bytes} bytes ({raw_bytes / 1024:.2f} KB)")
    print(f"  Gzipped JSON: {gzipped_bytes} bytes ({gzipped_bytes / 1024:.2f} KB)")

    start_dt = datetime.fromisoformat(data["start_time"].replace("Z", "+00:00"))
    _print_point_details("(3a) Sample point with risk >= 1:", data, start_dt, load_lb, min_level=1)
    _print_point_details("(3b) Sample point with risk >= 3 (Severe or No Travel):", data, start_dt, load_lb, min_level=3)


def main() -> None:
    parser = argparse.ArgumentParser(description="Check live /api/heatmap risk distribution.")
    parser.add_argument(
        "--load-lb",
        type=float,
        nargs="+",
        default=[45000.0],
        help="One or more load weights in lb (default: 45000).",
    )
    args = parser.parse_args()

    now_utc = datetime.now(timezone.utc)
    next_hour = (now_utc + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    departure_iso = next_hour.strftime("%Y-%m-%dT%H:%M:%SZ")

    for idx, weight in enumerate(args.load_lb):
        if idx > 0:
            print()
        run_check(weight, departure_iso)


if __name__ == "__main__":
    main()
