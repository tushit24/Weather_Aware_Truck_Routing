"""Corridor grid generation and 49-hour weather-risk heatmap service."""

from datetime import datetime, timedelta, timezone
import gzip
import json
from typing import Any, Sequence

from django.core.cache import cache

from .analyze import (
    _format_iso_utc,
    _parse_departure,
    _parse_load_lb,
    _parse_location,
    cache_route_set,
    get_cached_route_set,
)
from .errors import InvalidInputError, NotFoundError
from .geocoding import Place
from .geometry import haversine, perpendicular_offset, resample_every_n_miles
from .risk import assess_checkpoint
from .routing import RouteOption, RouteSearchResult, get_routes
from .weather import fetch_weather_batch, get_cached_weather_at

HEATMAP_HOURS = 49
GRID_STEP_MILES = 25.0
LATERAL_OFFSET_MILES = 15.0
DEDUPE_MILES = 8.0
MAX_GRID_POINTS = 200
MAX_GZIP_BYTES = 150 * 1024
HEATMAP_CACHE_TTL_SECONDS = 1800

TIMING_NOTE = (
    "Hour 0 is the effective departure floored to the UTC hour; frame h covers "
    "start_time + h hours using instantaneous wind_speed_10m at timestamp T and "
    "preceding-hour precipitation totals (rain+showers, snowfall) stamped at T "
    "(no temporal interpolation)."
)


def _dedupe_points_min_spacing(
    candidates: Sequence[list[float]],
    min_miles: float,
) -> list[list[float]]:
    lat_deg_tol = min_miles / 68.0
    lng_deg_tol = min_miles / 23.0
    kept: list[list[float]] = []

    for pt in candidates:
        lng, lat = pt[0], pt[1]
        too_close = False
        for existing in kept:
            if (
                abs(lng - existing[0]) <= lng_deg_tol
                and abs(lat - existing[1]) <= lat_deg_tol
                and haversine(pt, existing) < min_miles
            ):
                too_close = True
                break
        if not too_close:
            kept.append(pt)
    return kept


def build_corridor_grid(
    routes: Sequence[RouteOption],
    *,
    step_miles: float = GRID_STEP_MILES,
    lateral_offset_miles: float = LATERAL_OFFSET_MILES,
    dedupe_miles: float = DEDUPE_MILES,
    max_points: int = MAX_GRID_POINTS,
) -> list[Place]:
    """Build a stable, deduplicated corridor grid around all route options.

    Samples every ~25 miles along each route, adds +/-15 mile perpendicular
    lateral offsets, deduplicates points closer than ~8 miles, and widens the
    spacing smoothly if needed so total points stay <= ``max_points``.
    """
    candidates: list[list[float]] = []

    for route in routes:
        if not route.geometry:
            continue
        samples = resample_every_n_miles(route.geometry, step_miles)
        pts = [s.point for s in samples]
        for idx, pt in enumerate(pts):
            candidates.append(pt)
            if len(pts) >= 2:
                prev_pt = pts[max(0, idx - 1)]
                next_pt = pts[min(len(pts) - 1, idx + 1)]
                if prev_pt != next_pt:
                    candidates.append(
                        perpendicular_offset(
                            prev_pt, next_pt, -lateral_offset_miles, base_point=pt
                        )
                    )
                    candidates.append(
                        perpendicular_offset(
                            prev_pt, next_pt, lateral_offset_miles, base_point=pt
                        )
                    )

    cur_dedupe = float(dedupe_miles)
    kept = _dedupe_points_min_spacing(candidates, cur_dedupe)
    for _ in range(12):
        if len(kept) <= max_points:
            break
        cur_dedupe *= 1.25
        kept = _dedupe_points_min_spacing(candidates, cur_dedupe)

    if len(kept) > max_points:
        step = (len(kept) - 1) / (max_points - 1)
        kept = [kept[round(i * step)] for i in range(max_points)]

    return [Place(lat=pt[1], lng=pt[0]) for pt in kept]


def _resolve_routes_for_heatmap(
    payload: dict[str, Any],
) -> tuple[RouteSearchResult, str]:
    raw_route_set_id = str(payload.get("route_set_id") or "").strip()
    has_od = payload.get("origin") is not None and payload.get("destination") is not None

    if raw_route_set_id:
        cached = get_cached_route_set(raw_route_set_id)
        if cached is not None:
            return cached, raw_route_set_id
        if not has_od:
            raise NotFoundError(
                "Cached route_set_id was not found or expired; provide origin and destination.",
                code="route_set_not_found",
            )

    if not has_od:
        raise InvalidInputError(
            "Provide either a cached 'route_set_id' or both 'origin' and 'destination'.",
            code="missing_location",
        )

    origin = _parse_location(payload.get("origin"), "origin")
    destination = _parse_location(payload.get("destination"), "destination")
    route_result = get_routes(origin, destination)
    route_set_id = cache_route_set(origin, destination, route_result)
    return route_result, route_set_id


def _heatmap_cache_key(route_set_id: str, start_ts: int, load_lb: float) -> str:
    return f"heatmap_v1_{route_set_id}_{start_ts}_{round(load_lb, 2):.2f}"


def generate_heatmap(
    payload: dict[str, Any],
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Generate a 49-hour (0..48) weather-risk corridor heatmap payload."""
    if not isinstance(payload, dict):
        raise InvalidInputError("Request payload must be a JSON object.", code="invalid_payload")

    effective_departure = _parse_departure(payload.get("departure"), now_utc=now_utc)
    load_lb = _parse_load_lb(payload.get("load_lb"))
    route_result, route_set_id = _resolve_routes_for_heatmap(payload)

    # Hour 0 = effective departure floored to the UTC hour
    start_dt = effective_departure.replace(minute=0, second=0, microsecond=0)
    start_ts = int(start_dt.timestamp())

    cache_key = _heatmap_cache_key(route_set_id, start_ts, load_lb)
    cached_payload = cache.get(cache_key)
    if cached_payload is not None:
        return cached_payload

    grid_points = build_corridor_grid(route_result.routes)
    frame_times = [start_dt + timedelta(hours=h) for h in range(HEATMAP_HOURS)]

    points_with_etas = [
        (pt, frame_time)
        for frame_time in frame_times
        for pt in grid_points
    ]
    weather_warnings = fetch_weather_batch(points_with_etas, resilient=True)

    frames: list[list[int | None]] = []
    wind_frames: list[list[int | None]] = []
    rain_frames: list[list[int | None]] = []
    snow_frames: list[list[int | None]] = []
    missing_cells = 0
    clamped_to_horizon = False

    for frame_time in frame_times:
        frame_levels: list[int | None] = []
        wind_levels: list[int | None] = []
        rain_levels: list[int | None] = []
        snow_levels: list[int | None] = []

        for pt in grid_points:
            weather, beyond_horizon = get_cached_weather_at(pt, frame_time)
            if beyond_horizon:
                clamped_to_horizon = True

            if weather is None:
                missing_cells += 1
                frame_levels.append(None)
                wind_levels.append(None)
                rain_levels.append(None)
                snow_levels.append(None)
                continue

            assessment = assess_checkpoint(
                wind_mph=weather.wind_mph,
                rain_in_hr=weather.rain_in_hr,
                snow_in_hr=weather.snow_in_hr,
                load_lb=load_lb,
            )
            frame_levels.append(int(assessment.level))
            wind_levels.append(int(assessment.wind))
            rain_levels.append(int(assessment.rain))
            snow_levels.append(int(assessment.snow))

        frames.append(frame_levels)
        wind_frames.append(wind_levels)
        rain_frames.append(rain_levels)
        snow_frames.append(snow_levels)

    warnings = list(route_result.warnings)
    for w in weather_warnings:
        msg = f"Partial weather failure: {w}"
        if msg not in warnings:
            warnings.append(msg)
    if clamped_to_horizon:
        warnings.append(
            "One or more heatmap hours extended beyond the forecast horizon and used the latest available forecast hour."
        )

    total_cells = len(grid_points) * HEATMAP_HOURS
    weather_available = total_cells > 0 and missing_cells < total_cells

    response_payload: dict[str, Any] = {
        "route_set_id": route_set_id,
        "start_time": _format_iso_utc(start_dt),
        "effective_departure": _format_iso_utc(effective_departure),
        "timing_note": TIMING_NOTE,
        "hours": HEATMAP_HOURS,
        "point_count": len(grid_points),
        "points": [[round(pt.lat, 4), round(pt.lng, 4)] for pt in grid_points],
        "frames": frames,
        "condition_frames": {
            "wind": wind_frames,
            "rain": rain_frames,
            "snow": snow_frames,
        },
        "warnings": warnings,
        "weather_available": weather_available,
    }

    gzipped_bytes = len(
        gzip.compress(json.dumps(response_payload, separators=(",", ":")).encode("utf-8"))
    )
    if gzipped_bytes > MAX_GZIP_BYTES:
        response_payload.pop("condition_frames", None)

    if not weather_warnings and missing_cells == 0:
        cache.set(cache_key, response_payload, timeout=HEATMAP_CACHE_TTL_SECONDS)

    return response_payload
