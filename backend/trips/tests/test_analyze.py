"""Integration tests for POST /api/analyze with mocked routing and weather."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client
import pytest

from trips.services.analyze import analyze_trip
from trips.services.errors import InvalidInputError, UpstreamAPIError
from trips.services.geometry import perpendicular_offset
from trips.services.routing import RouteOption, RouteSearchResult
from trips.services.weather import HourlyWeather


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()


def _build_mock_route(route_id: str, summary: str, lat_offset_mi: float, dur_s: float) -> RouteOption:
    p0 = [-90.0, 40.0]
    p2 = [-88.0, 40.0]
    mid = perpendicular_offset(p0, p2, lat_offset_mi, base_point=[-89.0, 40.0])
    geom = [p0, [-89.5, (p0[1] + mid[1]) / 2.0], mid, [-88.5, (mid[1] + p2[1]) / 2.0], p2]
    return RouteOption(
        id=route_id,
        geometry=geom,
        distance_miles=110.0 + abs(lat_offset_mi) * 0.2,
        duration_seconds=dur_s,
        summary=summary,
        segment_durations=[dur_s / 4.0] * 4,
        segment_distances=[27.5] * 4,
    )


class TestAnalyzeEndpoint:
    @patch("trips.services.analyze.get_weather_with_status")
    @patch("trips.services.analyze.fetch_weather_batch")
    @patch("trips.services.analyze.get_routes")
    def test_analyze_success_recommends_safer_route(
        self,
        mock_get_routes,
        mock_fetch_batch,
        mock_get_weather,
    ):
        r1 = _build_mock_route("route-1", "I-80 E", 0.0, 7200.0)
        r2 = _build_mock_route("route-2", "I-88 W, I-80", 20.0, 7800.0)
        r3 = _build_mock_route("route-3", "I-88 W, I-80", -25.0, 8400.0)

        mock_get_routes.return_value = RouteSearchResult(
            routes=[r1, r2, r3],
            warnings=["Sample routing warning"],
        )

        def weather_for_point(place, eta):
            if abs(place.lat - 40.0) < 0.05 and abs(place.lng - (-89.0)) < 0.5:
                return HourlyWeather(wind_mph=46.0, rain_in_hr=0.0, snow_in_hr=0.0), False
            return HourlyWeather(wind_mph=10.0, rain_in_hr=0.0, snow_in_hr=0.0), False

        mock_get_weather.side_effect = weather_for_point

        departure = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        client = Client()
        response = client.post(
            "/api/analyze",
            data={
                "origin": "Davenport, IA",
                "destination": "Chicago, IL",
                "departure": departure,
                "load_lb": 40000,
                "interval": 25,
            },
            content_type="application/json",
        )

        assert response.status_code == 200
        assert mock_fetch_batch.call_count == 1
        data = response.json()

        assert data["weather_available"] is True
        assert "effective_departure" in data
        assert "route_set_id" in data
        assert data["warnings"] == ["Sample routing warning"]
        assert data["recommended_route_id"] == "route-2"
        assert "No Travel" in data["recommendation_reason"]
        assert len(data["routes"]) == 3
        assert len({r["label"] for r in data["routes"]}) == 3

        route1_data = data["routes"][0]
        assert route1_data["summary_stats"]["no_travel_miles"] > 0
        assert len(route1_data["checkpoints"]) >= 5
        cp0 = route1_data["checkpoints"][0]
        assert {"lat", "lng", "mile", "weight_miles", "eta", "weather", "risk_level", "risk_label", "reasons"} <= set(cp0.keys())

        from trips.services.geometry import cumulative_distances
        expected_dist = cumulative_distances(r1.geometry)[-1]
        assert sum(cp["weight_miles"] for cp in route1_data["checkpoints"]) == pytest.approx(expected_dist, abs=0.01)

    @patch("trips.services.analyze.get_weather_with_status")
    @patch("trips.services.analyze.fetch_weather_batch")
    @patch("trips.services.analyze.get_routes")
    def test_timezone_offset_gives_identical_etas_and_weather_lookups(
        self,
        mock_get_routes,
        mock_fetch_batch,
        mock_get_weather,
    ):
        r1 = _build_mock_route("route-1", "I-80 E", 0.0, 7200.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])
        mock_get_weather.return_value = (
            HourlyWeather(wind_mph=12.0, rain_in_hr=0.0, snow_in_hr=0.0),
            False,
        )

        now_fixed = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        res_offset = analyze_trip(
            {
                "origin": {"lat": 40.0, "lng": -90.0},
                "destination": {"lat": 40.0, "lng": -88.0},
                "departure": "2026-12-10T08:00:00-06:00",
                "load_lb": 35000,
                "interval": 50,
            },
            now_utc=now_fixed,
        )
        batch_offset = mock_fetch_batch.call_args.args[0]
        lookup_offset = [call.args for call in mock_get_weather.call_args_list]

        mock_fetch_batch.reset_mock()
        mock_get_weather.reset_mock()

        res_utc = analyze_trip(
            {
                "origin": {"lat": 40.0, "lng": -90.0},
                "destination": {"lat": 40.0, "lng": -88.0},
                "departure": "2026-12-10T14:00:00Z",
                "load_lb": 35000,
                "interval": 50,
            },
            now_utc=now_fixed,
        )
        batch_utc = mock_fetch_batch.call_args.args[0]
        lookup_utc = [call.args for call in mock_get_weather.call_args_list]

        assert res_offset == res_utc
        assert batch_offset == batch_utc
        assert lookup_offset == lookup_utc

    @patch("trips.services.analyze.get_weather_with_status")
    @patch("trips.services.analyze.fetch_weather_batch")
    @patch("trips.services.analyze.get_routes")
    def test_departure_within_1h_past_treated_as_now(
        self,
        mock_get_routes,
        mock_fetch_batch,
        mock_get_weather,
    ):
        r1 = _build_mock_route("route-1", "I-80 E", 0.0, 7200.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])
        mock_get_weather.return_value = (
            HourlyWeather(wind_mph=10.0, rain_in_hr=0.0, snow_in_hr=0.0),
            False,
        )

        now_fixed = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        thirty_min_ago = "2026-12-10T11:30:00Z"

        res = analyze_trip(
            {
                "origin": {"lat": 40.0, "lng": -90.0},
                "destination": {"lat": 40.0, "lng": -88.0},
                "departure": thirty_min_ago,
                "load_lb": 30000,
                "interval": 50,
            },
            now_utc=now_fixed,
        )
        assert res["routes"][0]["checkpoints"][0]["eta"] == "2026-12-10T12:00:00Z"

        sixty_five_min_ago = "2026-12-10T10:55:00Z"
        with pytest.raises(InvalidInputError) as exc_info:
            analyze_trip(
                {
                    "origin": {"lat": 40.0, "lng": -90.0},
                    "destination": {"lat": 40.0, "lng": -88.0},
                    "departure": sixty_five_min_ago,
                    "load_lb": 30000,
                },
                now_utc=now_fixed,
            )
        assert exc_info.value.code == "departure_in_past"

    @patch("trips.services.analyze.get_weather_with_status")
    @patch("trips.services.analyze.fetch_weather_batch")
    @patch("trips.services.analyze.get_routes")
    def test_beyond_horizon_weather_clamped_adds_warning(
        self,
        mock_get_routes,
        mock_fetch_batch,
        mock_get_weather,
    ):
        r1 = _build_mock_route("route-1", "I-80 E", 0.0, 7200.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1], warnings=[])
        mock_get_weather.return_value = (
            HourlyWeather(wind_mph=15.0, rain_in_hr=0.0, snow_in_hr=0.0),
            True,
        )

        departure = (datetime.now(timezone.utc) + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
        client = Client()
        response = client.post(
            "/api/analyze",
            data={
                "origin": {"lat": 40.0, "lng": -90.0},
                "destination": {"lat": 40.0, "lng": -88.0},
                "departure": departure,
                "load_lb": 30000,
                "interval": 50,
            },
            content_type="application/json",
        )
        assert response.status_code == 200
        data = response.json()
        assert data["weather_available"] is True
        assert any("forecast horizon" in w.lower() for w in data["warnings"])

    @patch("trips.services.analyze.fetch_weather_batch")
    @patch("trips.services.analyze.get_routes")
    def test_weather_failure_degrades_gracefully_with_200(self, mock_get_routes, mock_fetch_batch):
        r1 = _build_mock_route("route-1", "I-80 E", 0.0, 7200.0)
        r2 = _build_mock_route("route-2", "US-30 E", 15.0, 7800.0)
        mock_get_routes.return_value = RouteSearchResult(routes=[r1, r2], warnings=[])
        mock_fetch_batch.side_effect = UpstreamAPIError("Open-Meteo unavailable", status_code=502)

        departure = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        client = Client()
        response = client.post(
            "/api/analyze/",
            data={
                "origin": {"lat": 41.88, "lng": -87.63, "name": "Chicago"},
                "destination": {"lat": 39.74, "lng": -104.99, "name": "Denver"},
                "departure": departure,
                "load_lb": 35000,
                "interval": "auto",
            },
            content_type="application/json",
        )

        assert response.status_code == 200
        data = response.json()
        assert data["weather_available"] is False
        assert data["recommended_route_id"] == "route-1"
        assert any("unavailable" in w.lower() for w in data["warnings"])
        assert data["routes"][0]["summary_stats"] is None
        assert data["routes"][0]["checkpoints"][0]["weather"] is None

    def test_input_validation_errors(self):
        client = Client()
        past = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        far_future = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        valid_dep = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

        resp_naive = client.post(
            "/api/analyze",
            data={
                "origin": "Chicago",
                "destination": "Denver",
                "departure": "2026-12-10T14:00:00",
                "load_lb": 30000,
            },
            content_type="application/json",
        )
        assert resp_naive.status_code == 400
        assert resp_naive.json()["error"]["code"] == "invalid_departure"

        resp_past = client.post(
            "/api/analyze",
            data={"origin": "Chicago", "destination": "Denver", "departure": past, "load_lb": 30000},
            content_type="application/json",
        )
        assert resp_past.status_code == 400
        assert resp_past.json()["error"]["code"] == "departure_in_past"

        resp_horizon = client.post(
            "/api/analyze",
            data={"origin": "Chicago", "destination": "Denver", "departure": far_future, "load_lb": 30000},
            content_type="application/json",
        )
        assert resp_horizon.status_code == 400
        assert resp_horizon.json()["error"]["code"] == "departure_beyond_horizon"

        resp_load = client.post(
            "/api/analyze",
            data={"origin": "Chicago", "destination": "Denver", "departure": valid_dep, "load_lb": 0},
            content_type="application/json",
        )
        assert resp_load.status_code == 400
        assert resp_load.json()["error"]["code"] == "invalid_load"
