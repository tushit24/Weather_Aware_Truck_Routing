"""Mile-weighted route risk aggregation, labeling, and recommendation ranking."""

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from .risk import CheckpointAssessment, RiskLevel
from .routing import RouteOption
from .weather import HourlyWeather


@dataclass(frozen=True)
class AnalyzedCheckpoint:
    """Checkpoint enriched with weather data and risk assessment."""

    lat: float
    lng: float
    mile: float
    eta: datetime
    weather: HourlyWeather
    assessment: CheckpointAssessment


@dataclass(frozen=True)
class RouteSummaryStats:
    """Mile-weighted risk summary statistics for a single route."""

    no_travel_miles: float
    severe_miles: float
    high_miles: float
    moderate_miles: float
    low_miles: float
    avg_risk: float
    max_risk_level: RiskLevel


@dataclass(frozen=True)
class RouteAnalysis:
    """Complete risk analysis for a route option."""

    route: RouteOption
    label: str
    checkpoints: list[AnalyzedCheckpoint]
    stats: RouteSummaryStats


def _format_duration_delta(delta_seconds: float) -> str:
    total_mins = max(0, round(delta_seconds / 60.0))
    hours, mins = divmod(total_mins, 60)
    if hours > 0 and mins > 0:
        return f"+{hours}h {mins}m"
    if hours > 0:
        return f"+{hours}h"
    return f"+{mins}m"


def _format_distance_delta(delta_miles: float) -> str:
    rounded = round(delta_miles)
    if rounded >= 0:
        return f"+{rounded} mi"
    return f"{rounded} mi"


def build_route_labels(routes: Sequence[RouteOption]) -> list[str]:
    """Generate distinct human-readable route labels showing deltas vs fastest."""
    if not routes:
        return []

    fastest = routes[0]
    labels: list[str] = []
    seen: dict[str, int] = {}

    for idx, route in enumerate(routes):
        if idx == 0:
            base = f"Fastest · via {route.summary}"
        else:
            dist_delta = _format_distance_delta(route.distance_miles - fastest.distance_miles)
            dur_delta = _format_duration_delta(route.duration_seconds - fastest.duration_seconds)
            base = f"via {route.summary} ({dist_delta}, {dur_delta})"

        count = seen.get(base, 0) + 1
        seen[base] = count
        if count > 1:
            labels.append(f"{base} [Alt {idx + 1}]")
        else:
            labels.append(base)

    return labels


def compute_checkpoint_weights(miles: Sequence[float]) -> list[float]:
    """Compute mile ownership per checkpoint using half the gap to each neighbor."""
    n = len(miles)
    if n == 0:
        return []
    if n == 1:
        return [1.0]

    weights = [(miles[1] - miles[0]) / 2.0]
    for i in range(1, n - 1):
        weights.append((miles[i + 1] - miles[i - 1]) / 2.0)
    weights.append((miles[-1] - miles[-2]) / 2.0)
    return weights


def summarize_route_risk(checkpoints: Sequence[AnalyzedCheckpoint]) -> RouteSummaryStats:
    """Aggregate mile-weighted risk exposure across a route's checkpoints."""
    if not checkpoints:
        return RouteSummaryStats(
            no_travel_miles=0.0,
            severe_miles=0.0,
            high_miles=0.0,
            moderate_miles=0.0,
            low_miles=0.0,
            avg_risk=0.0,
            max_risk_level=RiskLevel.LOW,
        )

    miles = [cp.mile for cp in checkpoints]
    weights = compute_checkpoint_weights(miles)

    bucket_miles = {
        RiskLevel.LOW: 0.0,
        RiskLevel.MODERATE: 0.0,
        RiskLevel.HIGH: 0.0,
        RiskLevel.SEVERE: 0.0,
        RiskLevel.NO_TRAVEL: 0.0,
    }
    weighted_risk_sum = 0.0
    total_weight = 0.0
    max_level = RiskLevel.LOW

    for cp, weight in zip(checkpoints, weights):
        level = cp.assessment.level
        bucket_miles[level] += weight
        weighted_risk_sum += weight * float(level)
        total_weight += weight
        if level > max_level:
            max_level = level

    avg_risk = (
        weighted_risk_sum / total_weight
        if total_weight > 0.0
        else float(checkpoints[0].assessment.level)
    )

    return RouteSummaryStats(
        no_travel_miles=round(bucket_miles[RiskLevel.NO_TRAVEL], 2),
        severe_miles=round(bucket_miles[RiskLevel.SEVERE], 2),
        high_miles=round(bucket_miles[RiskLevel.HIGH], 2),
        moderate_miles=round(bucket_miles[RiskLevel.MODERATE], 2),
        low_miles=round(bucket_miles[RiskLevel.LOW], 2),
        avg_risk=round(avg_risk, 4),
        max_risk_level=max_level,
    )


def ranking_key(analysis: RouteAnalysis) -> tuple[float, float, float, float, float]:
    """Return SPEC ranking tuple: (no_travel_mi, severe_mi, high_mi, avg_risk, duration).

    Putting ``no_travel_miles`` first extends the brief's Severe/High hierarchy
    because No Travel conditions represent impassable or prohibited wind/precip.
    """
    return (
        analysis.stats.no_travel_miles,
        analysis.stats.severe_miles,
        analysis.stats.high_miles,
        analysis.stats.avg_risk,
        analysis.route.duration_seconds,
    )


def _format_duration_hm(seconds: float) -> str:
    total_mins = round(seconds / 60.0)
    hours, mins = divmod(total_mins, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    return f"{mins}m"


def _build_reason(
    best: RouteAnalysis,
    runner_up: RouteAnalysis | None,
    fastest: RouteAnalysis | None = None,
) -> str:
    best_name = best.label
    if runner_up is None:
        return (
            f"{best_name} is the only available route "
            f"(avg risk {best.stats.avg_risk:.2f}, max {best.stats.max_risk_level.label})."
        )

    other_name = runner_up.label
    b = best.stats
    o = runner_up.stats

    if b.no_travel_miles < o.no_travel_miles:
        return (
            f"Recommended {best_name} because it minimizes No Travel exposure "
            f"({b.no_travel_miles:.1f} vs {o.no_travel_miles:.1f} mi on {other_name})."
        )
    if b.severe_miles < o.severe_miles:
        return (
            f"Recommended {best_name} because it has fewer Severe weather miles "
            f"({b.severe_miles:.1f} vs {o.severe_miles:.1f} mi on {other_name})."
        )
    if b.high_miles < o.high_miles:
        return (
            f"Recommended {best_name} because it has fewer High risk miles "
            f"({b.high_miles:.1f} vs {o.high_miles:.1f} mi on {other_name})."
        )
    if b.avg_risk < o.avg_risk:
        return (
            f"Recommended {best_name} because it has the lowest mile-weighted average risk "
            f"({b.avg_risk:.2f} vs {o.avg_risk:.2f} on {other_name})."
        )
    if best.route.duration_seconds < runner_up.route.duration_seconds:
        fastest_note = ""
        if fastest is not None and fastest.route.id != best.route.id:
            if fastest.stats.no_travel_miles > b.no_travel_miles:
                fastest_note = f", while avoiding No Travel miles on {fastest.label}"
            elif fastest.stats.severe_miles > b.severe_miles:
                fastest_note = f", while avoiding Severe weather on {fastest.label}"
            elif fastest.stats.high_miles > b.high_miles or fastest.stats.avg_risk > b.avg_risk:
                fastest_note = f", with lower weather risk than {fastest.label}"
        return (
            f"Recommended {best_name}: tied with {other_name} on lowest weather risk "
            f"(avg {b.avg_risk:.2f}) with a shorter travel time "
            f"({_format_duration_hm(best.route.duration_seconds)} vs "
            f"{_format_duration_hm(runner_up.route.duration_seconds)}){fastest_note}."
        )
    return f"Recommended {best_name} (tied on weather risk and travel time)."


def recommend_best_route(analyses: Sequence[RouteAnalysis]) -> tuple[str, str]:
    """Select the recommended route ID and return a plain-English explanation."""
    if not analyses:
        raise ValueError("analyses must contain at least one RouteAnalysis")

    ranked = sorted(analyses, key=ranking_key)
    best = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    fastest = min(analyses, key=lambda a: a.route.duration_seconds)
    return best.route.id, _build_reason(best, runner_up, fastest=fastest)
