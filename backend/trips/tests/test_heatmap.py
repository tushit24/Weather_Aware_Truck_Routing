"""Unit and integration tests for corridor heatmap generation and GET/POST /api/heatmap."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
from django.core.cache import cache
from django.test import Client

from trips.services.geometry import haversine, perpendicular_offset
from trips.services.heatmap import build_corridor_grid
from trips.services.risk import assess_checkpoint
from trips.services.routing import RouteOption, RouteSearchResult


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()


def _build_long_route(route_id: str, summary: str, lat_offset_mi: float, length_deg: float = 12.0) -> RouteOption:
    # ~12 deg longitude at 40N is ~630 miles; 3 routes easily exceed 200 raw samples
    steps = 25
    coords = []
    for i in range(steps + 1):
        frac = i / steps
        lng = -100.0 + frac * length_deg
        offset = lat_offset_mi * (1.0 - abs(2.0 * frac - 1.0))
        pt = perpendicular_offset([-100.0, 40.0], [-88.0, 40.0], offset, base_point=[lng, 40.0])
        coords.append(pt)
    return RouteOption(
        id=route_id,
        geometry=coords,
        distance_miles=640.0,
        duration_seconds=36000.0,
        summary=summary,
        segment_durations=[36000.0 / steps] * steps,
        segment_distances=[640.0 / steps] * steps,
    )


def _mock_open_meteo_response(lat_str: str, lng_str: str, start_ts: int, wind: float = 10.0, rain: float = 0.0, snow: float = 0.0) -> Mock:
    lats = [float(x) for x in lat_str.split(",")]
    lngs = [float(x) for x in lng_str.split(",")]
    times = [start_ts + h * 3600 for h in range(49)]
    payload = [
        {
            "latitude": la,
            "longitude": lo,
            "hourly_units": {"time": "unixtime", "wind_speed_10m": "mp/h", "rain": "inch", "showers": "inch", "snowfall": "inch"},
            "hourly": {
                "time": times,
                "wind_speed_10m": [wind] * 49,
                "rain": [rain] * 49,
                "showers": [0.0] * 49,
                "snowfall": [snow] * 49,
            },
        }
        for la, lo in zip(lats, lngs)
    ]
    resp = Mock()
    resp.status_code = 200
    resp.json.return_value = payload if len(payload) > 1 else payload[0]
    return resp


class TestCorridorGrid:
    def test_grid_dedupes_within_8_miles_caps_at_200_and_order_is_stable(self):
        routes = [
            _build_long_route("route-1", "I-80", 0.0, length_deg=16.0),
            _build_long_route("route-2", "I-88", 20.0, length_deg=16.0),
            _build_long_route("route-3", "I-74", -20.0, length_deg=16.0),
        ]
        grid_a = build_corridor_grid(routes)
        grid_b = build_corridor_grid(routes)

        assert 1 <= len(grid_a) <= 200
        assert grid_a == grid_b  # Stable point order

        # All kept pairs are at least 8 miles apart
        for i in range(len(grid_a)):
            for j in range(i + 1, len(grid_a)):
                dist = haversine([grid_a[i].lng, grid_a[i].lat], [grid_a[j].lng, grid_a[j].lat])
                assert dist >= 8.0 - 1e-6


class TestHeatmapEndpoint:
    @patch("trips.services.weather._session.get")
    @patch("trips.services.heatmap.get_routes")
    def test_heatmap_49_frames_matches_assess_checkpoint_and_gzip(self, mock_get_routes, mock_weather_get):
        r1 = _build_long_route("route-1", "I-80", 0.0, length_deg=2.0)
        r2 = _build_long_route("route-2", "I-88", 20.0, length_deg=2.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1, r2], warnings=[])

        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).replace(minute=35, second=15, microsecond=0)
        floored_dt = dep_dt.replace(minute=0, second=0, microsecond=0)
        start_ts = int(floored_dt.timestamp())

        # Wind 42 mph + load 42,000 lb -> Severe (3) via load rule
        mock_weather_get.side_effect = lambda url, params, timeout: _mock_open_meteo_response(
            params["latitude"], params["longitude"], start_ts, wind=42.0, rain=0.12, snow=0.0
        )

        client = Client()
        response = client.post(
            "/api/heatmap",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -98.0},
                "departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "load_lb": 42000,
            },
            content_type="application/json",
            HTTP_ACCEPT_ENCODING="gzip",
        )

        assert response.status_code == 200
        assert response.get("Content-Encoding") == "gzip"
        data = json.loads(gzip.decompress(response.content).decode("utf-8"))

        assert data["hours"] == 49
        assert len(data["frames"]) == 49
        assert 1 <= len(data["points"]) <= 200
        assert data["point_count"] == len(data["points"])
        assert data["start_time"] == floored_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert "timing_note" in data
        assert data["weather_available"] is True

        expected = assess_checkpoint(wind_mph=42.0, rain_in_hr=0.12, snow_in_hr=0.0, load_lb=42000)
        assert all(level == int(expected.level) for level in data["frames"][0])
        assert all(level == int(expected.level) for level in data["frames"][48])
        assert data["condition_frames"]["wind"][0][0] == int(expected.wind)
        assert data["condition_frames"]["rain"][0][0] == int(expected.rain)
        assert data["condition_frames"]["snow"][0][0] == int(expected.snow)

    @patch("trips.services.weather._session.get")
    @patch("trips.services.analyze.get_routes")
    @patch("trips.services.heatmap.get_routes")
    def test_heatmap_get_reuses_route_set_id_from_analyze(
        self,
        mock_heatmap_get_routes,
        mock_analyze_get_routes,
        mock_weather_get,
    ):
        r1 = _build_long_route("route-1", "I-80", 0.0, length_deg=1.5)
        mock_analyze_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])

        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        start_ts = int(dep_dt.timestamp())
        mock_weather_get.side_effect = lambda url, params, timeout: _mock_open_meteo_response(
            params["latitude"], params["longitude"], start_ts, wind=10.0, rain=0.0, snow=0.0
        )

        client = Client()
        analyze_resp = client.post(
            "/api/analyze",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -98.5},
                "departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "load_lb": 30000,
                "interval": 50,
            },
            content_type="application/json",
        )
        assert analyze_resp.status_code == 200
        route_set_id = analyze_resp.json()["route_set_id"]

        heatmap_resp = client.get(
            f"/api/heatmap?route_set_id={route_set_id}&departure={dep_dt.strftime('%Y-%m-%dT%H:%M:%SZ')}&load_lb=30000"
        )
        assert heatmap_resp.status_code == 200
        mock_heatmap_get_routes.assert_not_called()
        assert heatmap_resp.json()["hours"] == 49

    @patch("trips.services.weather._metno_session.get")
    @patch("trips.services.weather._session.get")
    @patch("trips.services.heatmap.get_routes")
    def test_partial_weather_429_returns_200_with_warnings(
        self,
        mock_get_routes,
        mock_weather_get,
        mock_metno_get,
    ):
        # 3 long routes across 12 deg -> >50 grid points -> >=2 Open-Meteo chunks
        routes = [
            _build_long_route("route-1", "I-80", 0.0, length_deg=10.0),
            _build_long_route("route-2", "I-88", 20.0, length_deg=10.0),
            _build_long_route("route-3", "I-74", -20.0, length_deg=10.0),
        ]
        mock_get_routes.return_value = RouteSearchResult(routes=routes, warnings=[])

        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        start_ts = int(dep_dt.timestamp())

        call_num = 0

        def side_effect(url, params, timeout):
            nonlocal call_num
            call_num += 1
            if call_num == 2:
                rate_limited = Mock()
                rate_limited.status_code = 429
                return rate_limited
            return _mock_open_meteo_response(
                params["latitude"], params["longitude"], start_ts, wind=15.0
            )

        mock_weather_get.side_effect = side_effect
        metno_fail = Mock()
        metno_fail.status_code = 503
        mock_metno_get.return_value = metno_fail

        client = Client()
        response = client.post(
            "/api/heatmap/",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -90.0},
                "departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "load_lb": 35000,
            },
            content_type="application/json",
        )

        assert response.status_code == 200
        data = response.json()
        assert data["hours"] == 49
        assert data["weather_available"] is True
        assert any("429" in w or "partial weather" in w.lower() for w in data["warnings"])
        # First chunk succeeded (ints 0..4), second chunk failed (None)
        assert any(cell == 0 for cell in data["frames"][0])
        assert any(cell is None for cell in data["frames"][0])

    def test_heatmap_rejects_naive_departure(self):
        client = Client()
        resp = client.post(
            "/api/heatmap",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -98.0},
                "departure": "2026-12-10T12:00:00",
                "load_lb": 30000,
            },
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_departure"

    @patch("trips.services.weather._session.get")
    @patch("trips.services.heatmap.get_routes")
    def test_unknown_route_set_id_falls_back_to_origin_destination_with_warning(
        self,
        mock_get_routes,
        mock_weather_get,
    ):
        r1 = _build_long_route("route-1", "I-80", 0.0, length_deg=1.5)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])

        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        start_ts = int(dep_dt.timestamp())
        mock_weather_get.side_effect = lambda url, params, timeout: _mock_open_meteo_response(
            params["latitude"], params["longitude"], start_ts, wind=10.0
        )

        client = Client()
        resp = client.post(
            "/api/heatmap",
            data={
                "route_set_id": "expired-nonexistent-id",
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -98.5},
                "departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "load_lb": 30000,
            },
            content_type="application/json",
        )

        assert resp.status_code == 200
        mock_get_routes.assert_called_once()
        data = resp.json()
        assert data["hours"] == 49
        assert any("expired" in w.lower() or "re-computed" in w.lower() for w in data["warnings"])

    def test_unknown_route_set_id_without_origin_destination_returns_400(self):
        client = Client()
        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        resp = client.post(
            "/api/heatmap",
            data={
                "route_set_id": "expired-nonexistent-id",
                "departure": dep_dt,
                "load_lb": 30000,
            },
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "missing_or_expired_route_set"

    @patch("trips.services.weather._session.get")
    @patch("trips.services.heatmap.get_routes")
    def test_total_weather_failure_returns_200_with_weather_available_false(
        self,
        mock_get_routes,
        mock_weather_get,
    ):
        r1 = _build_long_route("route-1", "I-80", 0.0, length_deg=1.5)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])

        fail_resp = Mock()
        fail_resp.status_code = 503
        mock_weather_get.return_value = fail_resp

        client = Client()
        dep_dt = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        resp = client.post(
            "/api/heatmap",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -98.5},
                "departure": dep_dt,
                "load_lb": 35000,
            },
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["weather_available"] is False
        assert len(data["warnings"]) >= 1

    @patch("trips.services.weather._session.get")
    @patch("trips.services.heatmap.get_routes")
    def test_departure_near_15_day_limit_flags_beyond_horizon_from_hour(
        self,
        mock_get_routes,
        mock_weather_get,
    ):
        r1 = _build_long_route("route-1", "I-80", 0.0, length_deg=1.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])

        now_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        # Departure 14.5 days from now -> hours 0..23 inside 16-day forecast, hours 24..48 beyond
        dep_dt = now_hour + timedelta(days=14, hours=12)
        horizon_end_dt = now_hour + timedelta(days=15, hours=12)
        start_ts = int(dep_dt.timestamp())
        horizon_hours = int((horizon_end_dt - dep_dt).total_seconds() // 3600) + 1

        def mock_horizon_response(url, params, timeout):
            lats = [s.strip() for s in params["latitude"].split(",") if s.strip()]
            lngs = [s.strip() for s in params["longitude"].split(",") if s.strip()]
            times = [start_ts + h * 3600 for h in range(horizon_hours)]
            payload = [
                {
                    "latitude": float(la),
                    "longitude": float(lo),
                    "hourly_units": {"snowfall": "inch"},
                    "hourly": {
                        "time": times,
                        "wind_speed_10m": [12.0] * len(times),
                        "rain": [0.0] * len(times),
                        "showers": [0.0] * len(times),
                        "snowfall": [0.0] * len(times),
                    },
                }
                for la, lo in zip(lats, lngs)
            ]
            resp = Mock()
            resp.status_code = 200
            resp.json.return_value = payload
            return resp

        mock_weather_get.side_effect = mock_horizon_response

        client = Client()
        resp = client.post(
            "/api/heatmap",
            data={
                "origin": {"lat": 40.0, "lng": -100.0},
                "destination": {"lat": 40.0, "lng": -99.0},
                "departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "load_lb": 40000,
            },
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["hours"] == 49
        assert data["beyond_horizon_from_hour"] == horizon_hours
        assert any("horizon" in w.lower() for w in data["warnings"])
