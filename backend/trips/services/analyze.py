"""End-to-end trip weather-risk analysis orchestration for POST /api/analyze."""

from datetime import datetime, timedelta, timezone
import hashlib
import math
from typing import Any

from django.core.cache import cache

from .errors import InvalidInputError, UpstreamAPIError
from .geocoding import Place
from .geometry import simplify_rdp
from .recommend import (
    AnalyzedCheckpoint,
    RouteAnalysis,
    build_route_labels,
    compute_checkpoint_weights,
    recommend_best_route,
    summarize_route_risk,
)
from .risk import assess_checkpoint
from .routing import RouteSearchResult, get_routes
from .sampling import resolve_interval, sample_route_checkpoints
from .weather import fetch_weather_batch, get_weather_with_status

PAST_GRACE_HOURS = 1
FORECAST_HORIZON_DAYS = 15
ROUTE_SET_CACHE_TTL_SECONDS = 1800


def _route_set_cache_key(route_set_id: str) -> str:
    return f"route_set_v1_{route_set_id}"


def make_route_set_id(origin: str | Place, destination: str | Place) -> str:
    """Generate a deterministic short ID for an origin/destination route set."""
    o_str = f"{origin.lat:.4f},{origin.lng:.4f}" if isinstance(origin, Place) else origin.strip().lower()
    d_str = f"{destination.lat:.4f},{destination.lng:.4f}" if isinstance(destination, Place) else destination.strip().lower()
    digest = hashlib.sha256(f"{o_str}->{d_str}".encode("utf-8")).hexdigest()[:16]
    return digest


def cache_route_set(
    origin: str | Place,
    destination: str | Place,
    route_result: RouteSearchResult,
) -> str:
    """Cache a RouteSearchResult for reuse by /api/heatmap and return its route_set_id."""
    route_set_id = make_route_set_id(origin, destination)
    cache.set(
        _route_set_cache_key(route_set_id),
        route_result,
        timeout=ROUTE_SET_CACHE_TTL_SECONDS,
    )
    return route_set_id


def get_cached_route_set(route_set_id: str) -> RouteSearchResult | None:
    """Retrieve a cached RouteSearchResult by ``route_set_id``, if present."""
    cleaned = route_set_id.strip()
    if not cleaned:
        return None
    return cache.get(_route_set_cache_key(cleaned))


def _parse_location(value: Any, field_name: str) -> str | Place:
    if isinstance(value, Place):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise InvalidInputError(f"'{field_name}' cannot be empty.", code="invalid_location")
        return cleaned
    if isinstance(value, dict):
        if "lat" not in value or "lng" not in value:
            raise InvalidInputError(
                f"'{field_name}' object must contain 'lat' and 'lng'.",
                code="invalid_location",
            )
        return Place(
            lat=value["lat"],
            lng=value["lng"],
            name=str(value.get("name") or "").strip(),
        )
    raise InvalidInputError(
        f"'{field_name}' must be a place string or {{lat, lng, name}} object.",
        code="invalid_location",
    )


def _parse_departure(raw: Any, now_utc: datetime | None = None) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidInputError(
            "'departure' must be a valid ISO-8601 datetime string.",
            code="invalid_departure",
        )
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        raise InvalidInputError(
            "'departure' must be a valid ISO-8601 datetime string.",
            code="invalid_departure",
        ) from None

    if dt.tzinfo is None:
        raise InvalidInputError(
            "'departure' must include an explicit timezone offset or 'Z'.",
            code="invalid_departure",
        )
    dt = dt.astimezone(timezone.utc)

    now = now_utc or datetime.now(timezone.utc)
    if dt < now - timedelta(hours=PAST_GRACE_HOURS):
        raise InvalidInputError(
            "'departure' cannot be more than 1 hour in the past.",
            code="departure_in_past",
        )
    if dt < now:
        dt = now
    if dt > now + timedelta(days=FORECAST_HORIZON_DAYS):
        raise InvalidInputError(
            f"'departure' must be within Open-Meteo's {FORECAST_HORIZON_DAYS}-day forecast horizon.",
            code="departure_beyond_horizon",
        )
    return dt


def _parse_load_lb(raw: Any) -> float:
    if isinstance(raw, bool):
        raise InvalidInputError("'load_lb' must be a positive number.", code="invalid_load")
    try:
        load_val = float(raw)
    except (TypeError, ValueError):
        raise InvalidInputError("'load_lb' must be a positive number.", code="invalid_load") from None
    if not math.isfinite(load_val) or load_val <= 0.0:
        raise InvalidInputError("'load_lb' must be greater than 0.", code="invalid_load")
    return load_val


def _format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def analyze_trip(payload: dict[str, Any], now_utc: datetime | None = None) -> dict[str, Any]:
    """Validate trip inputs, generate 3 routes, fetch batched weather, and rank routes."""
    if not isinstance(payload, dict):
        raise InvalidInputError("Request body must be a JSON object.", code="invalid_payload")

    origin = _parse_location(payload.get("origin"), "origin")
    destination = _parse_location(payload.get("destination"), "destination")
    departure_utc = _parse_departure(payload.get("departure"), now_utc=now_utc)
    load_lb = _parse_load_lb(payload.get("load_lb"))
    interval_raw = payload.get("interval", "auto")
    resolve_interval(100.0, interval_raw)

    route_result = get_routes(origin, destination)
    route_set_id = cache_route_set(origin, destination, route_result)
    routes = route_result.routes
    labels = build_route_labels(routes)

    sampled_by_route = [
        sample_route_checkpoints(route, departure_utc, interval_raw)
        for route in routes
    ]
    simplified_geometries = [
        simplify_rdp(route.geometry, tolerance_miles=0.1, max_points=1500)
        for route in routes
    ]

    all_points_with_etas = [
        (cp.place, cp.eta)
        for checkpoints in sampled_by_route
        for cp in checkpoints
    ]

    warnings = list(route_result.warnings)
    try:
        fetch_weather_batch(all_points_with_etas)
    except UpstreamAPIError:
        return _build_weather_unavailable_response(
            route_set_id=route_set_id,
            effective_departure=_format_iso_utc(departure_utc),
            routes=routes,
            labels=labels,
            geometries=simplified_geometries,
            sampled_by_route=sampled_by_route,
            warnings=[
                *warnings,
                "Weather forecast is temporarily unavailable; showing routes without weather risk scoring.",
            ],
        )

    analyses: list[RouteAnalysis] = []
    serialized_routes = []
    clamped_to_horizon = False

    try:
        for route, label, geom, checkpoints in zip(
            routes, labels, simplified_geometries, sampled_by_route
        ):
            analyzed_cps: list[AnalyzedCheckpoint] = []
            serialized_cps: list[dict[str, Any]] = []
            cp_weights = compute_checkpoint_weights(
                [cp.distance_from_start for cp in checkpoints]
            )

            for cp, weight_mi in zip(checkpoints, cp_weights):
                weather, beyond_horizon = get_weather_with_status(cp.place, cp.eta)
                if beyond_horizon:
                    clamped_to_horizon = True
                assessment = assess_checkpoint(
                    wind_mph=weather.wind_mph,
                    rain_in_hr=weather.rain_in_hr,
                    snow_in_hr=weather.snow_in_hr,
                    load_lb=load_lb,
                )
                analyzed_cps.append(
                    AnalyzedCheckpoint(
                        lat=cp.place.lat,
                        lng=cp.place.lng,
                        mile=cp.distance_from_start,
                        eta=cp.eta,
                        weather=weather,
                        assessment=assessment,
                    )
                )
                serialized_cps.append(
                    {
                        "lat": round(cp.place.lat, 5),
                        "lng": round(cp.place.lng, 5),
                        "mile": round(cp.distance_from_start, 2),
                        "weight_miles": round(weight_mi, 4),
                        "eta": _format_iso_utc(cp.eta),
                        "weather": {
                            "wind_mph": round(weather.wind_mph, 2),
                            "rain_in_hr": round(weather.rain_in_hr, 3),
                            "snow_in_hr": round(weather.snow_in_hr, 3),
                        },
                        "risk_level": int(assessment.level),
                        "risk_label": assessment.level.label,
                        "wind_level": int(assessment.wind),
                        "base_wind_level": int(assessment.base_wind),
                        "rain_level": int(assessment.rain),
                        "snow_level": int(assessment.snow),
                        "reasons": assessment.reasons,
                    }
                )

            stats = summarize_route_risk(analyzed_cps)
            analyses.append(
                RouteAnalysis(
                    route=route,
                    label=label,
                    checkpoints=analyzed_cps,
                    stats=stats,
                )
            )
            serialized_routes.append(
                {
                    "id": route.id,
                    "summary": route.summary,
                    "label": label,
                    "geometry": geom,
                    "distance_miles": round(route.distance_miles, 2),
                    "duration_seconds": round(route.duration_seconds, 1),
                    "summary_stats": {
                        "no_travel_miles": stats.no_travel_miles,
                        "severe_miles": stats.severe_miles,
                        "high_miles": stats.high_miles,
                        "moderate_miles": stats.moderate_miles,
                        "low_miles": stats.low_miles,
                        "avg_risk": stats.avg_risk,
                        "max_risk_level": int(stats.max_risk_level),
                        "max_risk_label": stats.max_risk_level.label,
                    },
                    "checkpoints": serialized_cps,
                }
            )
    except UpstreamAPIError:
        return _build_weather_unavailable_response(
            route_set_id=route_set_id,
            effective_departure=_format_iso_utc(departure_utc),
            routes=routes,
            labels=labels,
            geometries=simplified_geometries,
            sampled_by_route=sampled_by_route,
            warnings=[
                *warnings,
                "Weather forecast is unavailable for part of the trip; showing routes without weather risk scoring.",
            ],
        )

    if clamped_to_horizon:
        warnings.append(
            "One or more checkpoint ETAs extended beyond the forecast horizon and used the latest available forecast hour."
        )

    recommended_id, reason = recommend_best_route(analyses)
    return {
        "route_set_id": route_set_id,
        "effective_departure": _format_iso_utc(departure_utc),
        "weather_available": True,
        "warnings": warnings,
        "recommended_route_id": recommended_id,
        "recommendation_reason": reason,
        "routes": serialized_routes,
    }


def _build_weather_unavailable_response(
    *,
    route_set_id: str | None = None,
    effective_departure: str | None = None,
    routes: list[Any],
    labels: list[str],
    geometries: list[list[list[float]]],
    sampled_by_route: list[list[Any]],
    warnings: list[str],
) -> dict[str, Any]:
    serialized_routes = []
    for route, label, geom, checkpoints in zip(
        routes, labels, geometries, sampled_by_route
    ):
        cp_weights = compute_checkpoint_weights(
            [cp.distance_from_start for cp in checkpoints]
        )
        serialized_routes.append(
            {
                "id": route.id,
                "summary": route.summary,
                "label": label,
                "geometry": geom,
                "distance_miles": round(route.distance_miles, 2),
                "duration_seconds": round(route.duration_seconds, 1),
                "summary_stats": None,
                "checkpoints": [
                    {
                        "lat": round(cp.place.lat, 5),
                        "lng": round(cp.place.lng, 5),
                        "mile": round(cp.distance_from_start, 2),
                        "weight_miles": round(weight_mi, 4),
                        "eta": _format_iso_utc(cp.eta),
                        "weather": None,
                        "risk_level": None,
                        "risk_label": None,
                        "reasons": [],
                    }
                    for cp, weight_mi in zip(checkpoints, cp_weights)
                ],
            }
        )
    return {
        "route_set_id": route_set_id,
        "effective_departure": effective_departure,
        "weather_available": False,
        "warnings": warnings,
        "recommended_route_id": routes[0].id,
        "recommendation_reason": (
            "Weather data is unavailable; recommending the fastest route by travel time."
        ),
        "routes": serialized_routes,
    }
