"""Unit tests for trips.services.weather with mocked Open-Meteo HTTP calls."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

import pytest
import requests
from django.core.cache import cache

from trips.services.errors import InvalidInputError, UpstreamAPIError
from trips.services.geocoding import Place
from trips.services.weather import (
    WEATHER_CACHE_TTL_SECONDS,
    fetch_weather_batch,
    get_weather_at,
    get_weather_with_status,
)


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
    def test_cache_ttl_is_30_minutes(self):
        assert WEATHER_CACHE_TTL_SECONDS == 1800

    @patch("trips.services.weather._session.get")
    def test_wind_interpolated_while_precip_uses_covering_hour_timestamp(self, mock_get):
        t0 = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC).timestamp())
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
        eta_exact = datetime.fromtimestamp(t0, tz=UTC)
        eta_mid = datetime.fromtimestamp(t0 + 900, tz=UTC)  # 25% through hour

        fetch_weather_batch([(pt, eta_exact), (pt, eta_mid)])
        w_exact = get_weather_at(pt, eta_exact)
        w_mid, beyond = get_weather_with_status(pt, eta_mid)

        # Only 1 HTTP call total; get_weather_* used cache
        assert mock_get.call_count == 1
        assert beyond is False
        _, kwargs = mock_get.call_args
        assert kwargs["params"]["hourly"] == "wind_speed_10m,rain,showers,snowfall"
        assert kwargs["params"]["wind_speed_unit"] == "mph"
        assert kwargs["params"]["precipitation_unit"] == "inch"
        assert kwargs["params"]["timeformat"] == "unixtime"
        assert kwargs["params"]["timezone"] == "UTC"
        assert "start_date" in kwargs["params"]
        assert "end_date" in kwargs["params"]
        assert "forecast_days" not in kwargs["params"]

        # Exact hour t0 uses t0 directly
        assert w_exact.wind_mph == pytest.approx(20.0)
        assert w_exact.rain_in_hr == pytest.approx(0.15)
        assert w_exact.snow_in_hr == pytest.approx(0.0)

        # 25% through (t0, t1]: wind linearly interpolated, precip uses covering ceil hour t1
        assert w_mid.wind_mph == pytest.approx(25.0)
        assert w_mid.rain_in_hr == pytest.approx(0.45)
        assert w_mid.snow_in_hr == pytest.approx(0.8)

    @patch("trips.services.weather._session.get")
    def test_beyond_horizon_eta_clamps_to_last_forecast_hour(self, mock_get):
        t0 = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC).timestamp())
        t1 = t0 + 3600
        mock_get.return_value = _mock_response(
            200,
            _mock_open_meteo_entry(
                40.0,
                -90.0,
                times=[t0, t1],
                winds=[12.0, 28.0],
                rains=[0.0, 0.2],
                showers=[0.0, 0.05],
                snows=[0.0, 0.4],
            ),
        )

        pt = Place(lat=40.0, lng=-90.0)
        eta_beyond = datetime.fromtimestamp(t1, tz=UTC) + timedelta(hours=6)

        fetch_weather_batch([(pt, eta_beyond)])
        weather, beyond = get_weather_with_status(pt, eta_beyond)

        assert beyond is True
        assert weather.wind_mph == pytest.approx(28.0)
        assert weather.rain_in_hr == pytest.approx(0.25)
        assert weather.snow_in_hr == pytest.approx(0.4)

    @patch("trips.services.weather._session.get")
    def test_chunks_at_50_points_and_caches_by_rounded_coord_and_hour(self, mock_get):
        t0 = int(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC).timestamp())
        eta = datetime.fromtimestamp(t0, tz=UTC)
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
        assert mock_get.call_count == 2

        near_pt = Place(lat=35.004, lng=-95.004)
        w = get_weather_at(near_pt, eta)
        assert w.wind_mph == pytest.approx(15.0)
        assert mock_get.call_count == 2

    def test_naive_datetime_rejected(self):
        pt = Place(lat=40.0, lng=-90.0)
        naive = datetime(2026, 12, 10, 12, 0, 0)
        with pytest.raises(InvalidInputError):
            get_weather_at(pt, naive)

    @patch("trips.services.weather._session.get")
    def test_analyze_day0_does_not_prevent_heatmap_48h_fetch_on_same_coord(self, mock_get):
        base_dt = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        t0 = int(base_dt.timestamp())
        t_day2 = t0 + 48 * 3600

        pt = Place(lat=40.0, lng=-90.0)
        # First call covers day 0 (analyze)
        mock_get.return_value = _mock_response(
            200,
            _mock_open_meteo_entry(
                40.0,
                -90.0,
                times=[t0 + h * 3600 for h in range(24)],
                winds=[10.0] * 24,
                rains=[0.0] * 24,
                showers=[0.0] * 24,
                snows=[0.0] * 24,
            ),
        )
        fetch_weather_batch([(pt, base_dt)])
        assert mock_get.call_count == 1

        # Second call covers +48h (heatmap) on the exact same coordinate -> must fetch!
        mock_get.return_value = _mock_response(
            200,
            _mock_open_meteo_entry(
                40.0,
                -90.0,
                times=[t0 + h * 3600 for h in range(72)],
                winds=[22.0] * 72,
                rains=[0.0] * 72,
                showers=[0.0] * 72,
                snows=[0.0] * 72,
            ),
        )
        fetch_weather_batch([(pt, base_dt + timedelta(hours=48))])
        assert mock_get.call_count == 2
        weather_48, beyond = get_weather_with_status(pt, datetime.fromtimestamp(t_day2, tz=UTC))
        assert beyond is False
        assert weather_48.wind_mph == pytest.approx(22.0)

    @patch("trips.services.weather._session.get")
    def test_timeout_raises_upstream_error(self, mock_get):
        mock_get.side_effect = requests.Timeout("timed out")
        pt = Place(lat=40.0, lng=-90.0)
        eta = datetime.fromtimestamp(1_796_822_400, tz=UTC)
        with pytest.raises(UpstreamAPIError) as exc_info:
            fetch_weather_batch([(pt, eta)])
        assert exc_info.value.status_code == 504

    def test_weather_session_fails_fast_on_429_without_retry_after_sleep(self):
        from trips.services.weather import _session

        adapter = _session.get_adapter("https://api.open-meteo.com")
        assert adapter.max_retries.respect_retry_after_header is False
        assert 429 not in adapter.max_retries.status_forcelist

    @patch("trips.services.weather._metno_session.get")
    @patch("trips.services.weather._session.get")
    def test_open_meteo_429_falls_back_to_cached_metno_tiles(
        self, mock_open_meteo_get, mock_metno_get
    ):
        rate_limited = Mock()
        rate_limited.status_code = 429
        mock_open_meteo_get.return_value = rate_limited

        t0_dt = datetime(2026, 12, 11, 18, 0, 0, tzinfo=UTC)
        t1_dt = t0_dt + timedelta(hours=1)
        t2_dt = t0_dt + timedelta(hours=7)

        metno_resp = Mock()
        metno_resp.status_code = 200
        metno_resp.json.return_value = {
            "properties": {
                "timeseries": [
                    {
                        "time": t0_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "data": {
                            "instant": {"details": {"wind_speed": 10.0, "air_temperature": 5.0}},
                            "next_1_hours": {
                                "summary": {"symbol_code": "heavyrain"},
                                "details": {"precipitation_amount": 12.7},
                            },
                        },
                    },
                    {
                        "time": t1_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "data": {
                            "instant": {"details": {"wind_speed": 20.0, "air_temperature": -2.0}},
                            "next_6_hours": {
                                "summary": {"symbol_code": "heavysnow"},
                                "details": {"precipitation_amount": 15.24},
                            },
                        },
                    },
                    {
                        "time": t2_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "data": {
                            "instant": {"details": {"wind_speed": 26.0, "air_temperature": -3.0}},
                            "next_6_hours": {
                                "summary": {"symbol_code": "cloudy"},
                                "details": {"precipitation_amount": 0.0},
                            },
                        },
                    },
                ]
            }
        }
        mock_metno_get.return_value = metno_resp

        p1 = Place(lat=40.65, lng=-73.90)
        p2 = Place(lat=40.68, lng=-73.92)  # shares same 0.35-deg MET Norway tile

        warnings = fetch_weather_batch(
            [(p1, t0_dt + timedelta(minutes=30)), (p2, t1_dt + timedelta(hours=3))]
        )
        assert warnings == []
        assert mock_open_meteo_get.call_count == 1
        assert mock_metno_get.call_count == 1  # coalesced into 1 tile fetch

        w_mid, beyond = get_weather_with_status(p1, t0_dt + timedelta(minutes=30))
        assert beyond is False
        # Wind interpolated between 10 m/s and 20 m/s -> 15 m/s * 2.23693629 = ~33.55 mph
        assert w_mid.wind_mph == pytest.approx(15.0 * 2.23693629, rel=1e-3)
        # Preceding hour rain at ceil_h (t1_dt) comes from t0_dt's next_1_hours: 12.7 mm = 0.50 in/hr
        assert w_mid.rain_in_hr == pytest.approx(0.50, rel=1e-3)

        # Gap-filled 6-hour snow interval: 15.24 mm / 6h = 2.54 mm/h = 0.1 in/h * 10 = 1.0 in/hr snow
        w_gap, _ = get_weather_with_status(p2, t1_dt + timedelta(hours=3))
        assert w_gap.snow_in_hr == pytest.approx(1.0, rel=1e-3)

        # Subsequent call within cooldown skips Open-Meteo completely and uses cached tile
        p3 = Place(lat=40.62, lng=-73.88)
        fetch_weather_batch([(p3, t0_dt + timedelta(hours=2))])
        assert mock_open_meteo_get.call_count == 1
        assert mock_metno_get.call_count == 1
