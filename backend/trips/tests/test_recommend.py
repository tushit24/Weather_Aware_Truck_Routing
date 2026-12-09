"""Unit tests for trips.services.recommend (mile weights, ranking, ties, No Travel)."""

from datetime import datetime, timezone

import pytest

from trips.services.recommend import (
    AnalyzedCheckpoint,
    RouteAnalysis,
    build_route_labels,
    compute_checkpoint_weights,
    recommend_best_route,
    summarize_route_risk,
)
from trips.services.risk import CheckpointAssessment, RiskLevel
from trips.services.routing import RouteOption
from trips.services.weather import HourlyWeather

ETA = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def _make_route(route_id: str, summary: str, dist: float, dur: float) -> RouteOption:
    return RouteOption(
        id=route_id,
        geometry=[[-90.0, 40.0], [-88.0, 40.0]],
        distance_miles=dist,
        duration_seconds=dur,
        summary=summary,
        segment_durations=[dur],
        segment_distances=[dist],
    )


def _cp(mile: float, level: RiskLevel) -> AnalyzedCheckpoint:
    return AnalyzedCheckpoint(
        lat=40.0,
        lng=-90.0,
        mile=mile,
        eta=ETA,
        weather=HourlyWeather(wind_mph=10.0, rain_in_hr=0.0, snow_in_hr=0.0),
        assessment=CheckpointAssessment(
            level=level,
            wind=level,
            base_wind=level,
            rain=RiskLevel.LOW,
            snow=RiskLevel.LOW,
            reasons=[],
        ),
    )


class TestRecommendationEngine:
    def test_checkpoint_weights_half_neighbor_rule(self):
        # Miles: 0, 10, 30, 50 -> weights: 5, 15, 20, 10 -> sum = 50
        weights = compute_checkpoint_weights([0.0, 10.0, 30.0, 50.0])
        assert weights == [5.0, 15.0, 20.0, 10.0]
        assert sum(weights) == 50.0

    def test_no_travel_route_loses_to_higher_severe_miles(self):
        # Route 1: 10 mi No Travel, 0 Severe -> loses!
        r1 = _make_route("route-1", "I-80", 100.0, 5000.0)
        cps1 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.LOW), _cp(100.0, RiskLevel.NO_TRAVEL)]
        # Weights: [25, 50, 25] -> 25 mi No Travel
        a1 = RouteAnalysis(r1, "Fastest · via I-80", cps1, summarize_route_risk(cps1))

        # Route 2: 0 No Travel, 50 mi Severe -> wins!
        r2 = _make_route("route-2", "I-70", 120.0, 6500.0)
        cps2 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.SEVERE), _cp(100.0, RiskLevel.LOW)]
        a2 = RouteAnalysis(r2, "via I-70 (+20 mi, +25m)", cps2, summarize_route_risk(cps2))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "No Travel" in reason

    def test_ties_broken_by_avg_risk_then_duration(self):
        # Equal no_travel (0), severe (0), high (0), equal avg_risk (1.0), route-2 faster
        r1 = _make_route("route-1", "I-80", 100.0, 7200.0)
        r2 = _make_route("route-2", "I-88", 100.0, 6600.0)
        cps = [_cp(0.0, RiskLevel.MODERATE), _cp(100.0, RiskLevel.MODERATE)]

        a1 = RouteAnalysis(r1, "via I-80", cps, summarize_route_risk(cps))
        a2 = RouteAnalysis(r2, "via I-88", cps, summarize_route_risk(cps))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "shorter travel time" in reason.lower()

    def test_avg_risk_tiebreaker_when_severe_and_high_miles_match(self):
        # Both have 0 no_travel, 0 severe, 0 high, but route-1 has Moderate vs Low
        r1 = _make_route("route-1", "I-80", 100.0, 6000.0)
        r2 = _make_route("route-2", "I-74", 110.0, 7000.0)

        cps1 = [_cp(0.0, RiskLevel.MODERATE), _cp(50.0, RiskLevel.MODERATE), _cp(100.0, RiskLevel.LOW)]
        cps2 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.LOW), _cp(100.0, RiskLevel.LOW)]

        a1 = RouteAnalysis(r1, "Fastest · via I-80", cps1, summarize_route_risk(cps1))
        a2 = RouteAnalysis(r2, "via I-74 (+10 mi, +17m)", cps2, summarize_route_risk(cps2))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "average risk" in reason.lower()

    def test_build_route_labels_distinguishes_identical_summaries(self):
        r1 = _make_route("route-1", "I-80", 1000.0, 56000.0)
        r2 = _make_route("route-2", "I-88 W, I-80", 1025.0, 60200.0)
        r3 = _make_route("route-3", "I-88 W, I-80", 1110.0, 63500.0)

        labels = build_route_labels([r1, r2, r3])
        assert len(set(labels)) == 3
        assert labels[0].startswith("Fastest")
        assert "+25 mi" in labels[1]
        assert "+110 mi" in labels[2]
