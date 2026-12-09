"""Pure pytest unit tests for trips.services.geometry (no Django dependency)."""

import math

import pytest

from trips.services.geometry import (
    cumulative_distances,
    geometry_overlap_ratio,
    haversine,
    initial_bearing_radians,
    interpolate_point_at_distance,
    perpendicular_offset,
    resample_every_n_miles,
    simplify_rdp,
)

CHICAGO = [-87.6298, 41.8781]
DENVER = [-104.9903, 39.7392]
ST_LOUIS = [-90.1994, 38.6270]
NYC = [-74.0060, 40.7128]
LAX = [-118.2437, 34.0522]


class TestHaversineAndCumulative:
    def test_zero_distance(self):
        assert haversine(CHICAGO, CHICAGO) == 0.0

    def test_known_great_circle_distances(self):
        # NYC to LAX is ~2,448 miles; Chicago to Denver is ~919 miles
        nyc_lax = haversine(NYC, LAX)
        chi_den = haversine(CHICAGO, DENVER)
        assert 2442.0 < nyc_lax < 2454.0
        assert 914.0 < chi_den < 924.0
        assert haversine(LAX, NYC) == pytest.approx(nyc_lax, rel=1e-9)

    def test_cumulative_distances_empty_single_and_zero_length_segments(self):
        assert cumulative_distances([]) == []
        assert cumulative_distances([CHICAGO]) == [0.0]

        mid = [-88.9146, 40.25255]
        dists = cumulative_distances([CHICAGO, CHICAGO, mid, mid, ST_LOUIS])
        assert len(dists) == 5
        assert dists[0] == 0.0
        assert dists[1] == 0.0
        assert dists[2] == pytest.approx(haversine(CHICAGO, mid), rel=1e-9)
        assert dists[3] == dists[2]
        assert dists[4] == pytest.approx(dists[2] + haversine(mid, ST_LOUIS), rel=1e-9)


class TestInterpolationAndResampling:
    def test_interpolate_endpoints_midpoint_and_zero_length_segments(self):
        line = [[-90.0, 40.0], [-90.0, 40.0], [-89.0, 40.0], [-89.0, 40.0]]
        total = haversine(line[0], line[-1])

        assert interpolate_point_at_distance(line, 0.0) == line[0]
        assert interpolate_point_at_distance(line, -5.0) == line[0]
        assert interpolate_point_at_distance(line, total + 10.0) == line[-1]

        mid = interpolate_point_at_distance(line, total / 2.0)
        assert mid[0] == pytest.approx(-89.5, abs=1e-4)
        assert mid[1] == pytest.approx(40.0, abs=1e-4)

    def test_interpolate_empty_raises(self):
        with pytest.raises(ValueError):
            interpolate_point_at_distance([], 5.0)

    def test_resample_every_n_miles_includes_endpoints(self):
        line = [[-90.0, 40.0], [-88.0, 40.0]]
        total = haversine(line[0], line[1])  # ~105.7 miles
        samples = resample_every_n_miles(line, 25.0)

        assert samples[0].distance_from_start == 0.0
        assert samples[0].point == line[0]
        assert samples[-1].distance_from_start == pytest.approx(total)
        assert samples[-1].point == line[1]
        assert [s.distance_from_start for s in samples[:-1]] == [0.0, 25.0, 50.0, 75.0, 100.0]

    def test_resample_interval_greater_than_route_length(self):
        line = [[-90.0, 40.0], [-89.5, 40.0]]
        total = haversine(line[0], line[1])  # ~26.4 miles
        samples = resample_every_n_miles(line, 50.0)

        assert len(samples) == 2
        assert samples[0].distance_from_start == 0.0
        assert samples[0].point == line[0]
        assert samples[1].distance_from_start == pytest.approx(total)
        assert samples[1].point == line[1]

    def test_resample_exact_multiple_does_not_duplicate_endpoint(self):
        # Construct a line whose exact length is 50.0 miles by placing endpoint at 50 mi
        end = perpendicular_offset([-90.0, 40.0], [-90.0, 41.0], 50.0, base_point=[-90.0, 40.0])
        line = [[-90.0, 40.0], end]
        samples = resample_every_n_miles(line, 25.0)

        assert len(samples) == 3
        assert [round(s.distance_from_start, 3) for s in samples] == [0.0, 25.0, 50.0]

    def test_resample_zero_length_segments(self):
        line = [CHICAGO, CHICAGO, ST_LOUIS, ST_LOUIS]
        samples = resample_every_n_miles(line, 100.0)
        assert samples[0].distance_from_start == 0.0
        assert samples[-1].distance_from_start == pytest.approx(haversine(CHICAGO, ST_LOUIS))

    def test_resample_invalid_interval_raises(self):
        with pytest.raises(ValueError):
            resample_every_n_miles([CHICAGO, ST_LOUIS], 0.0)


class TestPerpendicularOffsetAndOverlap:
    def test_perpendicular_offset_distance_and_angle(self):
        anchor = [
            (CHICAGO[0] + ST_LOUIS[0]) / 2.0,
            (CHICAGO[1] + ST_LOUIS[1]) / 2.0,
        ]
        right_pt = perpendicular_offset(CHICAGO, ST_LOUIS, 25.0, base_point=anchor)
        left_pt = perpendicular_offset(CHICAGO, ST_LOUIS, -25.0, base_point=anchor)

        assert haversine(anchor, right_pt) == pytest.approx(25.0, rel=1e-3)
        assert haversine(anchor, left_pt) == pytest.approx(25.0, rel=1e-3)
        assert haversine(right_pt, left_pt) == pytest.approx(50.0, rel=1e-2)

        route_bearing = initial_bearing_radians(CHICAGO, ST_LOUIS)
        for pt in (right_pt, left_pt):
            offset_bearing = initial_bearing_radians(anchor, pt)
            diff = abs((offset_bearing - route_bearing + math.pi) % (2 * math.pi) - math.pi)
            assert diff == pytest.approx(math.pi / 2.0, abs=0.05)

    def test_zero_offset_returns_anchor(self):
        pt = perpendicular_offset(CHICAGO, ST_LOUIS, 0.0)
        assert pt == [
            (CHICAGO[0] + ST_LOUIS[0]) / 2.0,
            (CHICAGO[1] + ST_LOUIS[1]) / 2.0,
        ]

    def test_geometry_overlap_ratio_by_distance(self):
        base = [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]]
        nearly_identical = [[-90.0, 40.005], [-89.0, 40.005], [-88.0, 40.005]]
        divergent = [[-90.0, 40.0], [-89.0, 40.6], [-88.0, 40.0]]

        assert geometry_overlap_ratio(base, base) == 1.0
        assert geometry_overlap_ratio(base, nearly_identical) > 0.90
        assert geometry_overlap_ratio(base, divergent) < 0.50


class TestSimplifyRDP:
    def test_removes_collinear_points_and_preserves_bend(self):
        # Straight line with intermediate collinear points, plus one 5-mile bend
        collinear = [[-90.0 + i * 0.1, 40.0] for i in range(11)]
        simplified = simplify_rdp(collinear, tolerance_miles=0.1)
        assert simplified == [collinear[0], collinear[-1]]

        bent = [[-90.0, 40.0], [-89.5, 40.0], [-89.5, 40.15], [-89.0, 40.0]]
        simplified_bent = simplify_rdp(bent, tolerance_miles=0.1)
        assert len(simplified_bent) == 4

    def test_enforces_max_points_cap(self):
        # Dense zigzag polyline of 200 points
        zigzag = [
            [-90.0 + i * 0.05, 40.0 + (0.02 if i % 2 else -0.02)]
            for i in range(200)
        ]
        simplified = simplify_rdp(zigzag, tolerance_miles=0.01, max_points=30)
        assert len(simplified) <= 30
        assert simplified[0] == zigzag[0]
        assert simplified[-1] == zigzag[-1]
