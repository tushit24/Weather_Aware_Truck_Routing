"""ETA-based checkpoint sampling along driving route geometries."""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .errors import InvalidInputError
from .geocoding import Place
from .geometry import cumulative_distances, resample_every_n_miles
from .routing import RouteOption

VALID_EXPLICIT_INTERVALS = (10, 25, 50)


@dataclass(frozen=True)
class SampledCheckpoint:
    """A weather sampling checkpoint along a route with its computed ETA."""

    place: Place
    distance_from_start: float
    eta: datetime


def resolve_interval(distance_miles: float, interval: int | str | None = "auto") -> int:
    """Resolve checkpoint spacing in miles from 10/25/50 or 'auto'.

    Auto spacing rules: <= 100 mi uses 10 mi, <= 500 mi uses 25 mi,
    and > 500 mi uses 50 mi.
    """
    if interval is None:
        interval = "auto"

    if isinstance(interval, str):
        cleaned = interval.strip().lower()
        if cleaned == "auto":
            if distance_miles <= 100.0:
                return 10
            if distance_miles <= 500.0:
                return 25
            return 50
        if cleaned in {"10", "25", "50"}:
            return int(cleaned)
        raise InvalidInputError(
            "interval must be 10, 25, 50, or 'auto'.",
            code="invalid_interval",
        )

    if isinstance(interval, bool) or not isinstance(interval, int):
        raise InvalidInputError(
            "interval must be 10, 25, 50, or 'auto'.",
            code="invalid_interval",
        )

    if interval not in VALID_EXPLICIT_INTERVALS:
        raise InvalidInputError(
            "interval must be 10, 25, 50, or 'auto'.",
            code="invalid_interval",
        )
    return interval


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise InvalidInputError(
            "Departure datetime must be timezone-aware.",
            code="invalid_departure",
        )
    return dt.astimezone(UTC)


def _cumulative_durations(segment_durations: Sequence[float]) -> list[float]:
    totals = [0.0]
    for dur in segment_durations:
        totals.append(totals[-1] + float(dur))
    return totals


def _elapsed_seconds_at_distance(
    cum_dists: Sequence[float],
    cum_durations: Sequence[float],
    segment_durations: Sequence[float],
    distance_miles: float,
) -> float:
    if len(cum_dists) <= 1 or distance_miles <= 0.0:
        return 0.0
    if distance_miles >= cum_dists[-1]:
        return cum_durations[-1]

    idx = bisect_right(cum_dists, distance_miles) - 1
    idx = max(0, min(idx, len(cum_dists) - 2))

    d0, d1 = cum_dists[idx], cum_dists[idx + 1]
    span = d1 - d0
    if span <= 0.0:
        return cum_durations[idx]

    t = (distance_miles - d0) / span
    return cum_durations[idx] + t * segment_durations[idx]


def sample_route_checkpoints(
    route: RouteOption,
    departure: datetime,
    interval: int | str | None = "auto",
) -> list[SampledCheckpoint]:
    """Sample checkpoints along ``route`` with ETAs interpolated from segment_durations.

    Always includes origin and destination. Each checkpoint's ETA equals
    ``departure`` plus the cumulative Mapbox segment durations interpolated
    within the enclosing polyline segment by distance.
    """
    dep_utc = _normalize_utc(departure)
    step_miles = resolve_interval(route.distance_miles, interval)

    resampled = resample_every_n_miles(route.geometry, step_miles)
    cum_dists = cumulative_distances(route.geometry)
    cum_durations = _cumulative_durations(route.segment_durations)

    checkpoints: list[SampledCheckpoint] = []
    for sample in resampled:
        elapsed_s = _elapsed_seconds_at_distance(
            cum_dists=cum_dists,
            cum_durations=cum_durations,
            segment_durations=route.segment_durations,
            distance_miles=sample.distance_from_start,
        )
        checkpoints.append(
            SampledCheckpoint(
                place=Place(lat=sample.lat, lng=sample.lng),
                distance_from_start=sample.distance_from_start,
                eta=dep_utc + timedelta(seconds=elapsed_s),
            )
        )
    return checkpoints
