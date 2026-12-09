"""Unit tests for trips.services.weather with mocked Open-Meteo HTTP calls."""

from datetime import datetime, timezone
from unittest.mock import Mock, patch

from django.core.cache import cache
import pytest
import requests

from trips.services.errors import UpstreamAPIError
from trips.services.geocoding import Place
from trips.services.weather import fetch_weather_batch, get_weather_at


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()


def _mock_open_meteo_entry(
    lat: float,
    lng: float,
    times: list[int],
    winds: list[float],
    rains: list[float],
    showers: list[float],
    snows: list[float],
    snow_unit: str = "inch",
) -> dict:
    return {
        "latitude": lat,
        "longitude": lng,
        "hourly_units": {
            "time": "unixtime",
            "wind_speed_10m": "mp/h",
            "rain": "inch",
            "showers": "inch",
            "snowfall": snow_unit,
        },
        "hourly": {
            "time": times,
            "wind_speed_10m": winds,
            "rain": rains,
            "showers": showers,
            "snowfall": snows,
        },
    }


def _mock_response(status_code: int = 200, json_data=None) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    return resp


class TestWeatherClient:
    @patch("trips.services.weather._session.get")
    def test_fetches_exact_params_sums_rain_and_showers_and_interpolates(self, mock_get):
        t0 = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc).timestamp())
        t1 = t0 + 3600
        mock_get.return_value = _mock_response(
            200,
            _mock_open_meteo_entry(
                41.88,
                -87.63,
                times=[t0, t1],
                winds=[20.0, 40.0],
                rains=[0.10, 0.30],
                showers=[0.05, 0.15],
                snows=[0.0, 0.8],
            ),
        )

        pt = Place(lat=41.8812, lng=-87.6298, name="Chicago")
        eta_mid = datetime.fromtimestamp(t0 + 900, tz=timezone.utc)  # 25% through hour

        fetch_weather_batch([(pt, eta_mid)])
        weather = get_weather_at(pt, eta_mid)

        # Only 1 HTTP call total; get_weather_at used cache
        assert mock_get.call_count == 1
        _, kwargs = mock_get.call_args
        assert kwargs["params"]["hourly"] == "wind_speed_10m,rain,showers,snowfall"
        assert kwargs["params"]["wind_speed_unit"] == "mph"
        assert kwargs["params"]["precipitation_unit"] == "inch"
        assert kwargs["params"]["timeformat"] == "unixtime"
        assert kwargs["params"]["timezone"] == "UTC"

        # 25% between (20, 0.15, 0.0) and (40, 0.45, 0.8)
        assert weather.wind_mph == pytest.approx(25.0)
        assert weather.rain_in_hr == pytest.approx(0.225)
        assert weather.snow_in_hr == pytest.approx(0.20)

    @patch("trips.services.weather._session.get")
    def test_chunks_at_50_points_and_caches_by_rounded_coord_and_hour(self, mock_get):
        t0 = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc).timestamp())
        eta = datetime.fromtimestamp(t0, tz=timezone.utc)
        points = [
            (Place(lat=35.0 + i * 0.05, lng=-95.0 - i * 0.05), eta)
            for i in range(65)
        ]

        def side_effect(url, params, timeout):
            lats = params["latitude"].split(",")
            lngs = params["longitude"].split(",")
            payload = [
                _mock_open_meteo_entry(
                    float(la), float(lo), [t0], [15.0], [0.0], [0.0], [0.0]
                )
                for la, lo in zip(lats, lngs)
            ]
            return _mock_response(200, payload)

        mock_get.side_effect = side_effect

        fetch_weather_batch(points)
        # 65 unique coords -> 2 chunks (50 + 15)
        assert mock_get.call_count == 2

        # Second call with coordinates rounding to same 2 decimals hits cache (0 new calls)
        near_pt = Place(lat=35.004, lng=-95.004)
        w = get_weather_at(near_pt, eta)
        assert w.wind_mph == pytest.approx(15.0)
        assert mock_get.call_count == 2

    @patch("trips.services.weather._session.get")
    def test_timeout_raises_upstream_error(self, mock_get):
        mock_get.side_effect = requests.Timeout("timed out")
        pt = Place(lat=40.0, lng=-90.0)
        eta = datetime.fromtimestamp(1_796_822_400, tz=timezone.utc)
        with pytest.raises(UpstreamAPIError) as exc_info:
            fetch_weather_batch([(pt, eta)])
        assert exc_info.value.status_code == 504
