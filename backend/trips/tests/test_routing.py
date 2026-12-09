"""Unit tests for trips.services.routing with mocked Mapbox HTTP calls."""

from unittest.mock import Mock, patch

import pytest
import requests

from trips.services.errors import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
    UpstreamAPIError,
)
from trips.services.geocoding import Place
from trips.services.routing import (
    METERS_PER_MILE,
    RouteOption,
    RouteSearchResult,
    get_routes,
)

ORIGIN = Place(lat=40.0, lng=-90.0, name="Origin")
DEST = Place(lat=40.0, lng=-88.0, name="Destination")


@pytest.fixture(autouse=True)
def set_mapbox_token(monkeypatch):
    monkeypatch.setenv("MAPBOX_TOKEN", "pk.secret-routing-token")


def _make_mapbox_route(
    coords: list[list[float]],
    distance_m: float = 170_000.0,
    duration_s: float = 9_000.0,
    legs: list[dict] | None = None,
) -> dict:
    if legs is None:
        seg_count = max(1, len(coords) - 1)
        legs = [
            {
                "summary": "I-80 E",
                "annotation": {
                    "duration": [duration_s / seg_count] * seg_count,
                    "distance": [distance_m / seg_count] * seg_count,
                },
            }
        ]
    return {
        "geometry": {"type": "LineString", "coordinates": coords},
        "distance": distance_m,
        "duration": duration_s,
        "legs": legs,
    }


def _mock_response(status_code: int = 200, json_data: dict | None = None) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    return resp


class TestRoutingService:
    @patch("trips.services.routing._session.get")
    def test_returns_three_routes_sorted_fastest_first_with_unit_conversion(self, mock_get):
        slow = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 39.5], [-88.0, 40.0]],
            distance_m=193_121.28,  # 120 miles
            duration_s=8700.0,
            legs=[
                {
                    "summary": "I-74 E",
                    "annotation": {
                        "duration": [4350.0, 4350.0],
                        "distance": [96_560.64, 96_560.64],
                    },
                }
            ],
        )
        fast = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            distance_m=160_934.4,  # 100 miles
            duration_s=7200.0,
            legs=[
                {
                    "summary": "I-80 E",
                    "annotation": {
                        "duration": [3600.0, 3600.0],
                        "distance": [80_467.2, 80_467.2],
                    },
                }
            ],
        )
        mid = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.5], [-88.0, 40.0]],
            distance_m=177_027.84,  # 110 miles
            duration_s=8000.0,
            legs=[
                {
                    "summary": "US-30 E",
                    "annotation": {
                        "duration": [4000.0, 4000.0],
                        "distance": [88_513.92, 88_513.92],
                    },
                }
            ],
        )
        mock_get.return_value = _mock_response(
            200, {"code": "Ok", "routes": [slow, fast, mid]}
        )

        result = get_routes(ORIGIN, DEST)

        assert mock_get.call_count == 1
        assert isinstance(result, RouteSearchResult)
        assert result.warnings == []
        assert len(result.routes) == 3
        assert all(isinstance(r, RouteOption) for r in result.routes)
        assert [r.id for r in result.routes] == ["route-1", "route-2", "route-3"]
        assert [r.duration_seconds for r in result.routes] == [7200.0, 8000.0, 8700.0]

        assert result.routes[0].distance_miles == pytest.approx(100.0)
        assert result.routes[0].segment_distances == pytest.approx([50.0, 50.0])
        assert result.routes[0].segment_durations == [3600.0, 3600.0]
        assert result.routes[0].summary == "I-80 E"

        _, kwargs = mock_get.call_args
        assert kwargs["params"]["geometries"] == "geojson"
        assert kwargs["params"]["overview"] == "full"
        assert kwargs["params"]["alternatives"] == "true"
        assert kwargs["params"]["annotations"] == "duration,distance"
        assert kwargs["timeout"] == 15.0

    @patch("trips.services.routing._session.get")
    def test_annotation_length_mismatch_distributes_duration_by_distance(self, mock_get):
        # 3 coords -> 2 segments; annotation only provides 1 entry -> fallback distribution
        route_a = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            distance_m=100 * METERS_PER_MILE,
            duration_s=7200.0,
            legs=[{"summary": "I-80 E", "annotation": {"duration": [999.0], "distance": [999.0]}}],
        )
        route_b = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.5], [-88.0, 40.0]],
            duration_s=8000.0,
        )
        route_c = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 39.5], [-88.0, 40.0]],
            duration_s=8500.0,
        )
        mock_get.return_value = _mock_response(
            200, {"code": "Ok", "routes": [route_a, route_b, route_c]}
        )

        result = get_routes(ORIGIN, DEST)
        r0 = result.routes[0]
        assert len(r0.segment_durations) == len(r0.geometry) - 1 == 2
        assert len(r0.segment_distances) == len(r0.geometry) - 1 == 2
        assert sum(r0.segment_durations) == pytest.approx(7200.0)
        assert r0.segment_durations[0] == pytest.approx(3600.0, rel=1e-2)
        assert r0.segment_durations[1] == pytest.approx(3600.0, rel=1e-2)

    @patch("trips.services.routing._session.get")
    def test_only_one_route_returned_triggers_parallel_perpendicular_fallback(self, mock_get):
        primary = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            distance_m=160_934.4,
            duration_s=7200.0,
        )
        south_fallback = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 39.7], [-88.0, 40.0]],
            distance_m=180_000.0,
            duration_s=8100.0,
            legs=[
                {"summary": "I-74 E", "annotation": {"duration": [4000.0], "distance": [88_000.0]}},
                {"summary": "I-55 N", "annotation": {"duration": [4100.0], "distance": [92_000.0]}},
            ],
        )
        north_fallback = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.3], [-88.0, 40.0]],
            distance_m=182_000.0,
            duration_s=8300.0,
            legs=[
                {"summary": "US-30 E", "annotation": {"duration": [4150.0], "distance": [91_000.0]}},
                {"summary": "US-30 E", "annotation": {"duration": [4150.0], "distance": [91_000.0]}},
            ],
        )

        mock_get.side_effect = [
            _mock_response(200, {"code": "Ok", "routes": [primary]}),
            _mock_response(200, {"code": "Ok", "routes": [south_fallback]}),
            _mock_response(200, {"code": "Ok", "routes": [north_fallback]}),
        ]

        result = get_routes(ORIGIN, DEST)

        assert mock_get.call_count == 3
        assert result.warnings == []
        assert len(result.routes) == 3
        assert [r.id for r in result.routes] == ["route-1", "route-2", "route-3"]
        assert result.routes[1].summary == "I-74 E, I-55 N"
        assert result.routes[1].segment_durations == [4000.0, 4100.0]
        assert result.routes[2].summary == "US-30 E"

        for call_index in (1, 2):
            called_url = mock_get.call_args_list[call_index].args[0]
            coords_part = called_url.split("/driving/")[1]
            assert len(coords_part.split(";")) == 3
            assert mock_get.call_args_list[call_index].kwargs["params"]["alternatives"] == "false"

    @patch("trips.services.routing._session.get")
    def test_dedupes_overlap_keeping_faster_route(self, mock_get):
        slower_dup = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            duration_s=7800.0,
            legs=[{"summary": "Slow I-80", "annotation": {"duration": [3900.0, 3900.0], "distance": [80000.0, 80000.0]}}],
        )
        faster_dup = _make_mapbox_route(
            [[-90.0, 40.005], [-89.0, 40.005], [-88.0, 40.005]],
            duration_s=7100.0,
            legs=[{"summary": "Fast I-80", "annotation": {"duration": [3550.0, 3550.0], "distance": [80000.0, 80000.0]}}],
        )
        route_b = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.4], [-88.0, 40.0]],
            duration_s=8200.0,
        )
        route_c = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 39.6], [-88.0, 40.0]],
            duration_s=8400.0,
        )

        mock_get.side_effect = [
            _mock_response(200, {"code": "Ok", "routes": [slower_dup, faster_dup, route_b]}),
            _mock_response(200, {"code": "Ok", "routes": [route_c]}),
            _mock_response(200, {"code": "Ok", "routes": [route_c]}),
        ]

        result = get_routes(ORIGIN, DEST)

        assert len(result.routes) == 3
        assert result.routes[0].summary == "Fast I-80"
        assert result.routes[0].duration_seconds == 7100.0

    @patch("trips.services.routing._session.get")
    def test_rejects_slow_routes_and_returns_partial_with_warnings(self, mock_get):
        primary = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            duration_s=6000.0,
        )
        too_slow = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 41.0], [-88.0, 40.0]],
            duration_s=9500.0,  # > 1.5 * 6000 = 9000
        )
        mock_get.side_effect = [
            _mock_response(200, {"code": "Ok", "routes": [primary]}),
            _mock_response(200, {"code": "Ok", "routes": [too_slow]}),
            _mock_response(200, {"code": "Ok", "routes": [primary]}),
            _mock_response(200, {"code": "Ok", "routes": [too_slow]}),
            _mock_response(200, {"code": "Ok", "routes": [primary]}),
            _mock_response(200, {"code": "Ok", "routes": [too_slow]}),
            _mock_response(200, {"code": "Ok", "routes": [primary]}),
        ]

        result = get_routes(ORIGIN, DEST)

        # Bounded: 1 primary + 2 tier-1 + 4 tier-2 = 7 calls, never loops or raises
        assert mock_get.call_count == 7
        assert len(result.routes) == 1
        assert len(result.warnings) == 2
        assert "Only 1 distinct route(s)" in result.warnings[0]
        assert "exceeding 1.5x" in result.warnings[1]

    def test_rejects_raw_unvalidated_list_input(self):
        with pytest.raises(InvalidInputError):
            get_routes([-90.0, 40.0], DEST)  # type: ignore[arg-type]

    def test_same_origin_and_destination_raises_invalid_input(self):
        with pytest.raises(InvalidInputError) as exc_info:
            get_routes(ORIGIN, Place(lat=ORIGIN.lat, lng=ORIGIN.lng, name="Same"))
        assert exc_info.value.code == "same_origin_destination"

    @patch("trips.services.routing._session.get")
    def test_no_route_found_raises_not_found(self, mock_get):
        mock_get.return_value = _mock_response(
            200, {"code": "NoRoute", "message": "No route found", "routes": []}
        )
        with pytest.raises(NotFoundError) as exc_info:
            get_routes(ORIGIN, DEST)
        assert exc_info.value.code == "no_route_found"

    @patch("trips.services.routing._session.get")
    def test_timeout_and_connection_errors_are_sanitized(self, mock_get):
        mock_get.side_effect = requests.Timeout(
            "Timed out on https://api.mapbox.com/directions/v5?access_token=pk.secret-routing-token"
        )
        with pytest.raises(UpstreamAPIError) as exc_info:
            get_routes(ORIGIN, DEST)
        assert exc_info.value.status_code == 504
        assert "pk.secret-routing-token" not in exc_info.value.message

    @patch("trips.services.routing._session.get")
    def test_missing_token_raises_configuration_error(self, mock_get, monkeypatch):
        monkeypatch.delenv("MAPBOX_TOKEN", raising=False)
        with pytest.raises(ConfigurationError):
            get_routes(ORIGIN, DEST)

    @patch("trips.services.routing._session.get")
    def test_collapses_consecutive_duplicate_roads_in_summary(self, mock_get):
        r1 = _make_mapbox_route(
            [[-90.0, 40.0], [-89.0, 40.0], [-88.0, 40.0]],
            duration_s=7200.0,
            legs=[{"summary": "I 88 West, I 80, I 80, I 76 West", "annotation": {"duration": [3600.0, 3600.0], "distance": [80000.0, 80000.0]}}],
        )
        r2 = _make_mapbox_route([[-90.0, 40.0], [-89.0, 40.5], [-88.0, 40.0]], duration_s=8000.0)
        r3 = _make_mapbox_route([[-90.0, 40.0], [-89.0, 39.5], [-88.0, 40.0]], duration_s=8200.0)
        mock_get.return_value = _mock_response(200, {"code": "Ok", "routes": [r1, r2, r3]})

        result = get_routes(ORIGIN, DEST)
        assert result.routes[0].summary == "I 88 West, I 80, I 76 West"
