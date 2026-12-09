"""Unit and API tests for trips.services.geocoding and GET /api/geocode."""

from unittest.mock import Mock, patch

import pytest
import requests
from django.core.cache import cache
from django.test import Client

from trips.services.errors import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
    UpstreamAPIError,
)
from trips.services.geocoding import Place, _session, resolve_place, suggest_places


@pytest.fixture(autouse=True)
def clear_django_cache(monkeypatch):
    cache.clear()
    monkeypatch.setenv("MAPBOX_TOKEN", "pk.secret-test-token")


def _mock_response(status_code: int = 200, json_data: dict | None = None) -> Mock:
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    return resp


class TestPlaceValidation:
    def test_valid_place_and_conversion(self):
        place = Place(lat=41.8781, lng=-87.6298, name="Chicago")
        assert place.lat == 41.8781
        assert place.lng == -87.6298
        assert place.to_lng_lat() == [-87.6298, 41.8781]

    @pytest.mark.parametrize(
        ("lat", "lng"),
        [
            (90.1, -87.6),
            (-90.1, -87.6),
            (41.8, 180.1),
            (41.8, -180.1),
            (float("nan"), -87.6),
            (41.8, float("inf")),
            (True, -87.6),
            ("abc", -87.6),
        ],
    )
    def test_invalid_coordinates_raise(self, lat, lng):
        with pytest.raises(InvalidInputError):
            Place(lat=lat, lng=lng)

    @pytest.mark.parametrize(
        "ambiguous",
        [
            "41.8781",
            "95.0, -87.6",
            "41.8781, -87.6298, 100",
            "41.8781, not_a_lng",
            "41.8781,",
        ],
    )
    @patch("trips.services.geocoding._session.get")
    def test_ambiguous_coordinate_strings_rejected(self, mock_get, ambiguous: str):
        with pytest.raises(InvalidInputError):
            resolve_place(ambiguous)
        mock_get.assert_not_called()


class TestGeocodingService:
    @patch("trips.services.geocoding._session.get")
    def test_suggest_places_us_focused_proximity_and_cached(self, mock_get):
        mock_get.return_value = _mock_response(
            200,
            {
                "features": [
                    {
                        "place_name": "Chicago, Illinois, United States",
                        "center": [-87.6298, 41.8781],
                    }
                ]
            },
        )
        prox = Place(lat=41.88, lng=-87.63, name="Near Chicago")

        first = suggest_places("Chicago", proximity=prox)
        second = suggest_places("  chicago  ", proximity=prox)

        assert len(first) == 1
        assert isinstance(first[0], Place)
        assert first[0].name == "Chicago, Illinois, United States"
        assert first[0].lat == pytest.approx(41.8781)
        assert first[0].lng == pytest.approx(-87.6298)
        assert second == first
        assert mock_get.call_count == 1

        _, kwargs = mock_get.call_args
        assert kwargs["params"]["country"] == "us"
        assert kwargs["params"]["autocomplete"] == "true"
        assert kwargs["params"]["proximity"] == "-87.63,-87.63" or kwargs["params"]["proximity"] == "-87.63,41.88"
        assert kwargs["params"]["proximity"] == "-87.63,41.88"
        assert kwargs["timeout"] == 10.0

    def test_min_three_characters_enforced(self):
        with pytest.raises(InvalidInputError) as exc_empty:
            suggest_places("")
        assert exc_empty.value.code == "missing_query"

        with pytest.raises(InvalidInputError) as exc_short:
            suggest_places("Ch")
        assert exc_short.value.code == "query_too_short"

    @patch("trips.services.geocoding._session.get")
    def test_resolve_place_not_found(self, mock_get):
        mock_get.return_value = _mock_response(200, {"features": []})
        with pytest.raises(NotFoundError):
            resolve_place("Nonexistentville, ZZ")

    @patch("trips.services.geocoding._session.get")
    def test_resolve_place_explicit_lat_lng_skips_http(self, mock_get):
        result = resolve_place("41.8781, -87.6298")
        assert result.lat == pytest.approx(41.8781)
        assert result.lng == pytest.approx(-87.6298)
        mock_get.assert_not_called()

    def test_missing_token_raises_configuration_error(self, monkeypatch):
        monkeypatch.delenv("MAPBOX_TOKEN", raising=False)
        with pytest.raises(ConfigurationError):
            suggest_places("Denver")

    @patch("trips.services.geocoding._session.get")
    def test_timeout_and_connection_errors_are_sanitized(self, mock_get):
        mock_get.side_effect = requests.ConnectionError(
            "Failed to reach https://api.mapbox.com/geocoding/v5?access_token=pk.secret-test-token"
        )
        with pytest.raises(UpstreamAPIError) as exc_info:
            suggest_places("Denver")
        assert "pk.secret-test-token" not in exc_info.value.message
        assert "access_token" not in exc_info.value.message

        mock_get.side_effect = requests.Timeout(
            "Timed out on https://api.mapbox.com/geocoding/v5?access_token=pk.secret-test-token"
        )
        with pytest.raises(UpstreamAPIError) as exc_timeout:
            suggest_places("Denver")
        assert exc_timeout.value.status_code == 504
        assert "pk.secret-test-token" not in exc_timeout.value.message

    def test_retry_session_configured_for_429_and_5xx(self):
        adapter = _session.get_adapter("https://api.mapbox.com")
        assert adapter.max_retries.total == 2
        assert set(adapter.max_retries.status_forcelist) >= {429, 500, 502, 503, 504}


class TestGeocodeEndpoint:
    @pytest.mark.parametrize(
        "path",
        ["/api/geocode?q=Chicago", "/api/geocode/?q=Chicago&proximity=41.88,-87.63"],
    )
    @patch("trips.services.geocoding._session.get")
    def test_geocode_endpoint_returns_200(self, mock_get, path: str):
        mock_get.return_value = _mock_response(
            200,
            {
                "features": [
                    {
                        "place_name": "Chicago, Illinois, United States",
                        "center": [-87.6298, 41.8781],
                    }
                ]
            },
        )
        client = Client()
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {
            "results": [
                {
                    "name": "Chicago, Illinois, United States",
                    "lat": 41.8781,
                    "lng": -87.6298,
                }
            ]
        }

    def test_geocode_validation_errors_handled_by_drf_exception_handler(self):
        client = Client()

        resp_missing = client.get("/api/geocode")
        assert resp_missing.status_code == 400
        assert resp_missing.json()["error"]["code"] == "missing_query"

        resp_short = client.get("/api/geocode?q=LA")
        assert resp_short.status_code == 400
        assert resp_short.json()["error"]["code"] == "query_too_short"

        resp_bad_prox = client.get("/api/geocode?q=Chicago&proximity=95,-87")
        assert resp_bad_prox.status_code == 400
        assert resp_bad_prox.json()["error"]["code"] == "invalid_coordinates"

    @patch("trips.services.geocoding._session.get")
    def test_geocode_upstream_failure_returns_structured_json(self, mock_get):
        mock_get.return_value = _mock_response(503, {})
        client = Client()
        response = client.get("/api/geocode?q=Seattle")
        assert response.status_code == 502
        payload = response.json()
        assert payload["error"]["code"] == "geocoding_http_error"
