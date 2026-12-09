"""Unit tests for trips.services.recommend (mile weights, ranking, ties, No Travel)."""

from datetime import datetime, timezone

import pytest

from trips.services.geometry import cumulative_distances, perpendicular_offset
from trips.services.recommend import (
    AnalyzedCheckpoint,
    RouteAnalysis,
    RouteSummaryStats,
    build_route_labels,
    compute_checkpoint_weights,
    recommend_best_route,
    summarize_route_risk,
)
from trips.services.risk import CheckpointAssessment, RiskLevel
from trips.services.routing import RouteOption
from trips.services.sampling import sample_route_checkpoints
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
    def test_checkpoint_weights_half_neighbor_rule_and_sum_to_route_distance(self):
        # Explicit non-uniform milestones
        weights = compute_checkpoint_weights([0.0, 10.0, 30.0, 50.0])
        assert weights == [5.0, 15.0, 20.0, 10.0]
        assert sum(weights) == 50.0

        # Sampled multi-segment route -> weights sum exactly to total route distance
        p0 = [-90.0, 40.0]
        p1 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -35.0, base_point=p0)
        p2 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -22.0, base_point=p1)
        geom = [p0, p1, p2]
        total_mi = cumulative_distances(geom)[-1]
        route = RouteOption(
            id="route-1",
            geometry=geom,
            distance_miles=total_mi,
            duration_seconds=3600.0,
            summary="I-55 N",
            segment_durations=[2100.0, 1500.0],
            segment_distances=[35.0, 22.0],
        )
        sampled = sample_route_checkpoints(route, ETA, interval=25)
        sampled_weights = compute_checkpoint_weights([cp.distance_from_start for cp in sampled])
        assert sum(sampled_weights) == pytest.approx(total_mi, rel=1e-9)

    def test_no_travel_route_loses_to_higher_severe_miles(self):
        r1 = _make_route("route-1", "I-80", 100.0, 5000.0)
        cps1 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.LOW), _cp(100.0, RiskLevel.NO_TRAVEL)]
        a1 = RouteAnalysis(r1, "Fastest · via I-80", cps1, summarize_route_risk(cps1))

        r2 = _make_route("route-2", "I-70", 120.0, 6500.0)
        cps2 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.SEVERE), _cp(100.0, RiskLevel.LOW)]
        a2 = RouteAnalysis(r2, "via I-70 (+20 mi, +25m)", cps2, summarize_route_risk(cps2))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "No Travel" in reason

    def test_0_01_severe_mile_difference_ties_after_rounding_and_falls_through(self):
        # Route 1: 10.00 severe miles, 20.0 high miles
        # Route 2: 10.01 severe miles, 0.0 high miles -> rounds to 10.0 vs 10.0, falls through to high_miles!
        r1 = _make_route("route-1", "I-80", 100.0, 6000.0)
        r2 = _make_route("route-2", "I-70", 105.0, 6500.0)
        stats1 = RouteSummaryStats(
            no_travel_miles=0.0,
            severe_miles=10.00,
            high_miles=20.0,
            moderate_miles=0.0,
            low_miles=70.0,
            avg_risk=0.70,
            max_risk_level=RiskLevel.SEVERE,
        )
        stats2 = RouteSummaryStats(
            no_travel_miles=0.0,
            severe_miles=10.01,
            high_miles=0.0,
            moderate_miles=0.0,
            low_miles=94.99,
            avg_risk=0.30,
            max_risk_level=RiskLevel.SEVERE,
        )

        a1 = RouteAnalysis(r1, "Fastest · via I-80", [], stats1)
        a2 = RouteAnalysis(r2, "via I-70 (+5 mi, +8m)", [], stats2)

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "fewer high risk miles" in reason.lower()

    def test_ties_broken_by_avg_risk_then_duration(self):
        r1 = _make_route("route-1", "I-80", 100.0, 7200.0)
        r2 = _make_route("route-2", "I-88", 100.0, 6600.0)
        cps = [_cp(0.0, RiskLevel.MODERATE), _cp(100.0, RiskLevel.MODERATE)]

        a1 = RouteAnalysis(r1, "via I-80", cps, summarize_route_risk(cps))
        a2 = RouteAnalysis(r2, "via I-88", cps, summarize_route_risk(cps))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "shorter travel time" in reason.lower()

    def test_avg_risk_tiebreaker_when_severe_and_high_miles_match(self):
        r1 = _make_route("route-1", "I-80", 100.0, 6000.0)
        r2 = _make_route("route-2", "I-74", 110.0, 7000.0)

        cps1 = [_cp(0.0, RiskLevel.MODERATE), _cp(50.0, RiskLevel.MODERATE), _cp(100.0, RiskLevel.LOW)]
        cps2 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.LOW), _cp(100.0, RiskLevel.LOW)]

        a1 = RouteAnalysis(r1, "Fastest · via I-80", cps1, summarize_route_risk(cps1))
        a2 = RouteAnalysis(r2, "via I-74 (+10 mi, +17m)", cps2, summarize_route_risk(cps2))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "average risk" in reason.lower()

    def test_all_no_travel_routes_advise_delaying_departure(self):
        r1 = _make_route("route-1", "I-80", 100.0, 5000.0)
        r2 = _make_route("route-2", "I-70", 120.0, 6000.0)
        cps1 = [_cp(0.0, RiskLevel.NO_TRAVEL), _cp(100.0, RiskLevel.NO_TRAVEL)]
        cps2 = [_cp(0.0, RiskLevel.LOW), _cp(50.0, RiskLevel.NO_TRAVEL), _cp(100.0, RiskLevel.LOW)]
        a1 = RouteAnalysis(r1, "Route 1", cps1, summarize_route_risk(cps1))
        a2 = RouteAnalysis(r2, "Route 2", cps2, summarize_route_risk(cps2))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-2"
        assert "consider delaying departure" in reason.lower()
        assert "Route 2" in reason
        assert "route-2" not in reason

    def test_all_low_risk_returns_clean_recommendation_reason(self):
        r1 = _make_route("route-1", "I-80", 100.0, 6000.0)
        r2 = _make_route("route-2", "I-88", 110.0, 6600.0)
        cps = [_cp(0.0, RiskLevel.LOW), _cp(100.0, RiskLevel.LOW)]
        a1 = RouteAnalysis(r1, "Fastest · via I-80", cps, summarize_route_risk(cps))
        a2 = RouteAnalysis(r2, "via I-88 (+10 mi, +10m)", cps, summarize_route_risk(cps))

        rec_id, reason = recommend_best_route([a1, a2])
        assert rec_id == "route-1"
        assert reason == "All routes are Low risk; the fastest route is recommended."
        assert "Fastest ·" not in reason

    def test_build_route_labels_collapses_duplicate_roads_and_distinguishes_routes(self):
        r1 = _make_route("route-1", "I 80, I 80", 1000.0, 56000.0)
        r2 = _make_route("route-2", "I 88 West, I 80, I 80, I 76 West", 1025.0, 60200.0)
        r3 = _make_route("route-3", "I 88 West, I 80, I 80, I 76 West", 1110.0, 63500.0)

        labels = build_route_labels([r1, r2, r3])
        assert len(set(labels)) == 3
        assert labels[0] == "Fastest · via I 80"
        assert labels[1].startswith("via I 88 West, I 80, I 76 West (+25 mi,")
        assert labels[2].startswith("via I 88 West, I 80, I 76 West (+110 mi,")
