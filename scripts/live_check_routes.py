"""One-off live Mapbox check script (not part of pytest)."""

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

from trips.services.routing import get_routes  # noqa: E402


def check_corridor(origin: str, destination: str) -> None:
    print(f"=== {origin} -> {destination} ===")
    result = get_routes(origin, destination)
    print(f"Route count: {len(result.routes)}")
    if result.warnings:
        print(f"Warnings: {result.warnings}")
    for route in result.routes:
        expected_segments = len(route.geometry) - 1
        durations_match = len(route.segment_durations) == expected_segments
        distances_match = len(route.segment_distances) == expected_segments
        hours = route.duration_seconds / 3600.0
        print(
            f"  {route.id} | {route.summary} | "
            f"{route.distance_miles:.2f} mi | {route.duration_seconds:.0f} s ({hours:.2f} hr) | "
            f"coords={len(route.geometry)} | seg_dur={len(route.segment_durations)} | "
            f"seg_dist={len(route.segment_distances)} | "
            f"annotations_match_geometry={durations_match and distances_match}"
        )


def main() -> None:
    check_corridor("Chicago, IL", "Denver, CO")
    print()
    check_corridor("Denver, CO", "Salt Lake City, UT")


if __name__ == "__main__":
    main()
