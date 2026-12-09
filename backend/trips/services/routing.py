"""Mapbox Directions routing service returning distinct driving route options."""

import os
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import requests

from .errors import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
    UpstreamAPIError,
)
from .geocoding import Place, resolve_place
from .geometry import (
    geometry_overlap_ratio,
    haversine,
    interpolate_point_at_distance,
    perpendicular_offset,
)
from .http import create_retry_session

MAPBOX_DIRECTIONS_URL = "https://api.mapbox.com/directions/v5/mapbox/driving/{coords}"
DIRECTIONS_TIMEOUT_SECONDS = 15.0
METERS_PER_MILE = 1609.344
MAX_OVERLAP_RATIO = 0.90
MAX_DURATION_MULTIPLIER = 1.5
TARGET_ROUTE_COUNT = 3

_session = create_retry_session()


@dataclass(frozen=True)
class RouteOption:
    """A single driving route option returned by Mapbox Directions."""

    id: str
    geometry: list[list[float]]
    distance_miles: float
    duration_seconds: float
    summary: str
    segment_durations: list[float]
    segment_distances: list[float]


@dataclass(frozen=True)
class RouteSearchResult:
    """Collection of distinct routes sorted fastest-first plus any warnings."""

    routes: list[RouteOption]
    warnings: list[str]


def _get_mapbox_token() -> str:
    token = os.environ.get("MAPBOX_TOKEN", "").strip()
    if not token:
        raise ConfigurationError("MAPBOX_TOKEN environment variable is not configured.")
    return token


def _resolve_place_input(endpoint: str | Place, label: str) -> Place:
    if isinstance(endpoint, Place):
        return endpoint
    if isinstance(endpoint, str):
        return resolve_place(endpoint)
    raise InvalidInputError(
        f"{label} must be a Place or location string.",
        code="invalid_location",
    )


def _extract_summary(legs: list[dict]) -> str:
    parts: list[str] = []
    for leg in legs:
        raw_summary = str(leg.get("summary") or "")
        for token in raw_summary.split(","):
            name = token.strip()
            if name and (not parts or parts[-1] != name):
                parts.append(name)
    return ", ".join(parts) if parts else "Driving route"


def _align_segment_metrics(
    geometry: list[list[float]],
    duration_seconds: float,
    raw_durations: list[float],
    raw_distances_m: list[float],
) -> tuple[list[float], list[float]]:
    expected = len(geometry) - 1
    if len(raw_distances_m) == expected:
        segment_distances = [d / METERS_PER_MILE for d in raw_distances_m]
    else:
        segment_distances = [
            haversine(geometry[i], geometry[i + 1]) for i in range(expected)
        ]

    if len(raw_durations) == expected:
        segment_durations = raw_durations
    else:
        total_seg_dist = sum(segment_distances)
        if total_seg_dist > 0.0:
            segment_durations = [
                duration_seconds * (seg_dist / total_seg_dist)
                for seg_dist in segment_distances
            ]
        else:
            segment_durations = [duration_seconds / expected] * expected

    return segment_durations, segment_distances


def _parse_route(raw_route: dict, index: int) -> RouteOption:
    coords_raw = raw_route.get("geometry", {}).get("coordinates")
    if not coords_raw or len(coords_raw) < 2:
        raise UpstreamAPIError(
            "Mapbox Directions route is missing valid GeoJSON geometry.",
            code="directions_invalid_response",
        )

    geometry = [[float(pt[0]), float(pt[1])] for pt in coords_raw]
    distance_miles = float(raw_route["distance"]) / METERS_PER_MILE
    duration_seconds = float(raw_route["duration"])

    legs = raw_route.get("legs") or []
    raw_durations: list[float] = []
    raw_distances_m: list[float] = []
    for leg in legs:
        annotation = leg.get("annotation") or {}
        raw_durations.extend(float(d) for d in (annotation.get("duration") or []))
        raw_distances_m.extend(float(d) for d in (annotation.get("distance") or []))

    segment_durations, segment_distances = _align_segment_metrics(
        geometry=geometry,
        duration_seconds=duration_seconds,
        raw_durations=raw_durations,
        raw_distances_m=raw_distances_m,
    )

    return RouteOption(
        id=f"candidate-{index}",
        geometry=geometry,
        distance_miles=distance_miles,
        duration_seconds=duration_seconds,
        summary=_extract_summary(legs),
        segment_durations=segment_durations,
        segment_distances=segment_distances,
    )


def _fetch_mapbox_directions(
    waypoints: Sequence[Sequence[float]],
    *,
    alternatives: bool,
) -> list[RouteOption]:
    token = _get_mapbox_token()
    coords_str = ";".join(f"{pt[0]},{pt[1]}" for pt in waypoints)
    url = MAPBOX_DIRECTIONS_URL.format(coords=coords_str)
    params = {
        "access_token": token,
        "geometries": "geojson",
        "overview": "full",
        "alternatives": "true" if alternatives else "false",
        "annotations": "duration,distance",
    }

    try:
        response = _session.get(url, params=params, timeout=DIRECTIONS_TIMEOUT_SECONDS)
    except requests.Timeout:
        raise UpstreamAPIError(
            "Mapbox Directions request timed out.",
            code="directions_timeout",
            status_code=504,
        ) from None
    except requests.RequestException as exc:
        raise UpstreamAPIError(
            f"Mapbox Directions request failed ({type(exc).__name__}).",
            code="directions_failed",
            status_code=502,
        ) from None

    try:
        payload = response.json()
    except ValueError as exc:
        raise UpstreamAPIError(
            f"Mapbox Directions returned non-JSON HTTP {response.status_code}.",
            code="directions_invalid_response",
            status_code=502,
        ) from exc

    code = payload.get("code")
    if response.status_code == 422 or code in ("NoRoute", "NoSegment"):
        raise NotFoundError(
            "No driving route found between origin and destination.",
            code="no_route_found",
        )

    if response.status_code != 200 or (code is not None and code != "Ok"):
        raise UpstreamAPIError(
            f"Mapbox Directions returned HTTP {response.status_code}.",
            code="directions_http_error",
            status_code=502,
        )

    raw_routes = payload.get("routes") or []
    if not raw_routes:
        raise NotFoundError(
            "No driving route found between origin and destination.",
            code="no_route_found",
        )

    try:
        return [_parse_route(route, i) for i, route in enumerate(raw_routes)]
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamAPIError(
            "Mapbox Directions returned malformed route data.",
            code="directions_invalid_response",
            status_code=502,
        ) from exc


def _dedupe_keep_faster(candidates: Sequence[RouteOption]) -> list[RouteOption]:
    """Sort candidates fastest-first and keep routes overlapping <= MAX_OVERLAP_RATIO."""
    sorted_candidates = sorted(candidates, key=lambda r: r.duration_seconds)
    distinct: list[RouteOption] = []
    for candidate in sorted_candidates:
        if all(
            geometry_overlap_ratio(candidate.geometry, kept.geometry) <= MAX_OVERLAP_RATIO
            for kept in distinct
        ):
            distinct.append(candidate)
    return distinct


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _fetch_via_candidate(
    origin_lng_lat: Sequence[float],
    via_lng_lat: Sequence[float],
    dest_lng_lat: Sequence[float],
) -> list[RouteOption]:
    try:
        return _fetch_mapbox_directions(
            [origin_lng_lat, via_lng_lat, dest_lng_lat],
            alternatives=False,
        )
    except NotFoundError:
        return []


def get_routes(
    origin: str | Place,
    destination: str | Place,
) -> RouteSearchResult:
    """Return up to 3 distinct driving routes sorted fastest-first plus warnings.

    Requests Mapbox Directions with ``alternatives=true`` first. If fewer than
    3 distinct routes (<=90% geometry overlap) are returned, dispatches bounded
    perpendicular-offset via-waypoint requests (``alternatives=false``) in
    parallel across both sides of the origin->destination bearing anchored at the
    primary route's midpoint. Candidates slower than 1.5x the fastest route are
    rejected, and if fewer than 3 distinct routes remain, returns what exists
    alongside descriptive warnings.
    """
    origin_place = _resolve_place_input(origin, "origin")
    dest_place = _resolve_place_input(destination, "destination")
    origin_lng_lat = origin_place.to_lng_lat()
    dest_lng_lat = dest_place.to_lng_lat()

    if haversine(origin_lng_lat, dest_lng_lat) < 0.25:
        raise InvalidInputError(
            "Origin and destination must be different locations.",
            code="same_origin_destination",
        )

    primary_candidates = _fetch_mapbox_directions(
        [origin_lng_lat, dest_lng_lat],
        alternatives=True,
    )
    fastest_duration = min(route.duration_seconds for route in primary_candidates)
    max_allowed_duration = fastest_duration * MAX_DURATION_MULTIPLIER

    pool: list[RouteOption] = [
        route for route in primary_candidates if route.duration_seconds <= max_allowed_duration
    ]
    rejected_slow_count = len(primary_candidates) - len(pool)
    distinct = _dedupe_keep_faster(pool)

    if len(distinct) < TARGET_ROUTE_COUNT:
        primary = distinct[0]
        midpoint = (
            interpolate_point_at_distance(primary.geometry, primary.distance_miles / 2.0)
            if primary.distance_miles > 0.0
            else [
                (origin_lng_lat[0] + dest_lng_lat[0]) / 2.0,
                (origin_lng_lat[1] + dest_lng_lat[1]) / 2.0,
            ]
        )
        base_dist = max(primary.distance_miles, haversine(origin_lng_lat, dest_lng_lat), 10.0)
        tiers = (
            (_clamp(base_dist * 0.15, 5.0, 50.0),),
            (_clamp(base_dist * 0.30, 10.0, 90.0), _clamp(base_dist * 0.45, 15.0, 130.0)),
        )

        for tier_magnitudes in tiers:
            if len(distinct) >= TARGET_ROUTE_COUNT:
                break
            via_points = [
                perpendicular_offset(
                    origin_lng_lat,
                    dest_lng_lat,
                    sign * magnitude,
                    base_point=midpoint,
                )
                for magnitude in tier_magnitudes
                for sign in (1.0, -1.0)
            ]
            with ThreadPoolExecutor(max_workers=len(via_points)) as executor:
                futures = [
                    executor.submit(
                        _fetch_via_candidate,
                        origin_lng_lat,
                        via_pt,
                        dest_lng_lat,
                    )
                    for via_pt in via_points
                ]
                for future in futures:
                    for cand in future.result():
                        if cand.duration_seconds <= max_allowed_duration:
                            pool.append(cand)
                        else:
                            rejected_slow_count += 1
            distinct = _dedupe_keep_faster(pool)

    final_routes = [
        replace(route, id=f"route-{idx}")
        for idx, route in enumerate(distinct[:TARGET_ROUTE_COUNT], start=1)
    ]

    warnings: list[str] = []
    if len(final_routes) < TARGET_ROUTE_COUNT:
        warnings.append(
            f"Only {len(final_routes)} distinct route(s) found within 90% overlap "
            f"and 1.5x duration limits."
        )
        if rejected_slow_count > 0:
            warnings.append(
                f"Excluded {rejected_slow_count} candidate route(s) exceeding 1.5x fastest duration."
            )

    return RouteSearchResult(routes=final_routes, warnings=warnings)
