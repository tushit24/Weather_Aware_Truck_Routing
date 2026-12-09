"""Unit tests for trips.services.sampling including hand-computed ETA check."""

from datetime import datetime, timedelta, timezone

import pytest

from trips.services.errors import InvalidInputError
from trips.services.geometry import haversine, perpendicular_offset
from trips.services.routing import RouteOption
from trips.services.sampling import resolve_interval, sample_route_checkpoints


class TestResolveInterval:
    def test_auto_thresholds(self):
        assert resolve_interval(50.0, "auto") == 10
        assert resolve_interval(100.0, "auto") == 10
        assert resolve_interval(100.1, "auto") == 25
        assert resolve_interval(500.0, "auto") == 25
        assert resolve_interval(500.1, "auto") == 50

    def test_explicit_intervals_and_validation(self):
        assert resolve_interval(800.0, 10) == 10
        assert resolve_interval(800.0, "25") == 25
        assert resolve_interval(800.0, 50) == 50

        for bad in (15, "15", True, 0, -10, "weekly"):
            with pytest.raises(InvalidInputError):
                resolve_interval(200.0, bad)


class TestSampleRouteCheckpoints:
    def test_hand_computed_eta_with_unequal_segment_speeds(self):
        # Construct 3 collinear points due north: 10 mi + 10 mi = 20 mi total
        p0 = [-90.0, 40.0]
        p1 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -10.0, base_point=p0)
        p2 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -10.0, base_point=p1)

        seg0_mi = haversine(p0, p1)
        seg1_mi = haversine(p1, p2)
        assert seg0_mi == pytest.approx(10.0, rel=1e-4)
        assert seg1_mi == pytest.approx(10.0, rel=1e-4)

        # Segment 0: 10 mi in 600s (60 mph); Segment 1: 10 mi in 1200s (30 mph)
        route = RouteOption(
            id="route-1",
            geometry=[p0, p1, p2],
            distance_miles=20.0,
            duration_seconds=1800.0,
            summary="I-55 N",
            segment_durations=[600.0, 1200.0],
            segment_distances=[seg0_mi, seg1_mi],
        )

        departure = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        # Interval 10 mi -> checkpoints at 0, 10, 20 mi; let's also test midpoint via 10 mi
        #Wait: use interval=10? Better: make 3 segments or check interval=10 and manually verify:
        # With interval=10: 0 mi -> +0s, 10 mi -> +600s, 20 mi -> +1800s.
        # Let's make segment 0 = 15 mi (900s) or sample 0, 10, 20:
        checkpoints = sample_route_checkpoints(route, departure, interval=10)
        assert len(checkpoints) == 3
        assert checkpoints[0].distance_from_start == 0.0
        assert checkpoints[0].eta == departure
        assert checkpoints[1].distance_from_start == 10.0
        assert checkpoints[1].eta == departure + timedelta(seconds=600)
        assert checkpoints[2].distance_from_start == pytest.approx(20.0, rel=1e-4)
        assert checkpoints[2].eta == departure + timedelta(seconds=1800)

    def test_hand_computed_eta_interpolates_within_segment(self):
        # Single straight 20-mile route split into two 10-mile segments:
        # Seg 0 (0-10 mi): 600s; Seg 1 (10-20 mi): 1200s.
        # Put a 15-mile segment 0 and 15-mile segment 1 (total 30 mi) with interval=10:
        # Checkpoint at 20 mi sits 1/3 into Seg 1 (15..30 mi) -> 600 + (5/15)*1200 = 1000s!
        p0 = [-90.0, 40.0]
        p1 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -15.0, base_point=p0)
        p2 = perpendicular_offset([-90.0, 40.0], [-89.0, 40.0], -15.0, base_point=p1)

        route = RouteOption(
            id="route-1",
            geometry=[p0, p1, p2],
            distance_miles=30.0,
            duration_seconds=1800.0,
            summary="I-55 N",
            segment_durations=[600.0, 1200.0],
            segment_distances=[15.0, 15.0],
        )
        departure = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        checkpoints = sample_route_checkpoints(route, departure, interval=10)

        # Checkpoints at 0, 10, 20, 30 mi:
        # 0 mi: 0s
        # 10 mi (2/3 of seg 0): 2/3 * 600 = 400s
        # 20 mi (1/3 of seg 1): 600 + 1/3 * 1200 = 1000s
        # 30 mi: 1800s
        assert [round(cp.distance_from_start, 2) for cp in checkpoints] == [0.0, 10.0, 20.0, 30.0]
        assert checkpoints[0].eta == departure
        assert abs((checkpoints[1].eta - (departure + timedelta(seconds=400))).total_seconds()) < 0.1
        assert abs((checkpoints[2].eta - (departure + timedelta(seconds=1000))).total_seconds()) < 0.1
        assert abs((checkpoints[3].eta - (departure + timedelta(seconds=1800))).total_seconds()) < 0.1
