"""Unit tests for proxy-aware DRF throttling and structured 429 error JSON."""

from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.test import override_settings
from rest_framework.settings import reload_api_settings
from rest_framework.test import APIClient

from trips.services.geocoding import Place


@pytest.fixture(autouse=True)
def _clear_throttle_cache():
    cache.clear()
    yield
    cache.clear()


def _reload_drf_settings(rates: dict[str, str], num_proxies: int):
    return override_settings(
        REST_FRAMEWORK={
            "EXCEPTION_HANDLER": "trips.exceptions.custom_exception_handler",
            "NUM_PROXIES": num_proxies,
            "DEFAULT_THROTTLE_RATES": rates,
        }
    )


def test_analyze_throttle_returns_structured_429_json():
    rates = {"geocode": "120/min", "analyze": "2/min", "heatmap": "20/min"}
    with _reload_drf_settings(rates, num_proxies=0):
        reload_api_settings(setting="REST_FRAMEWORK", value=None)
        client = APIClient()
        with patch("trips.views.analyze_trip", return_value={"routes": []}):
            assert client.post("/api/analyze", {}, format="json").status_code == 200
            assert client.post("/api/analyze", {}, format="json").status_code == 200
            res = client.post("/api/analyze", {}, format="json")

        assert res.status_code == 429
        data = res.json()
        assert data["error"]["code"] == "rate_limit_exceeded"
        assert "Too many requests" in data["error"]["message"]


def test_heatmap_throttle_returns_structured_429_json():
    rates = {"geocode": "120/min", "analyze": "20/min", "heatmap": "1/min"}
    with _reload_drf_settings(rates, num_proxies=0):
        reload_api_settings(setting="REST_FRAMEWORK", value=None)
        client = APIClient()
        with patch("trips.views.generate_heatmap", return_value={"points": [], "frames": []}):
            assert client.post("/api/heatmap", {}, format="json").status_code == 200
            res = client.post("/api/heatmap", {}, format="json")

        assert res.status_code == 429
        assert res.json()["error"]["code"] == "rate_limit_exceeded"


def test_geocode_throttle_uses_rightmost_client_ip_with_num_proxies():
    rates = {"geocode": "1/min", "analyze": "20/min", "heatmap": "20/min"}
    with _reload_drf_settings(rates, num_proxies=1):
        reload_api_settings(setting="REST_FRAMEWORK", value=None)
        client = APIClient()
        place = Place(lat=41.88, lng=-87.63, name="Chicago, IL")
        with patch("trips.views.suggest_places", return_value=[place]):
            # Two requests from the same rightmost client IP behind proxy share one bucket.
            # A spoofed leftmost XFF value must NOT bypass the limit.
            r1 = client.get(
                "/api/geocode?q=Chicago",
                HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.9",
            )
            r2 = client.get(
                "/api/geocode?q=Chicago",
                HTTP_X_FORWARDED_FOR="198.51.100.2, 203.0.113.9",
            )
            # Different rightmost client IP is tracked independently.
            r3 = client.get(
                "/api/geocode?q=Chicago",
                HTTP_X_FORWARDED_FOR="198.51.100.2, 203.0.113.10",
            )

        assert r1.status_code == 200
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "rate_limit_exceeded"
        assert r3.status_code == 200


def test_num_proxies_1_ignores_extra_left_x_forwarded_for_entry():
    from rest_framework.test import APIRequestFactory

    from trips.throttles import GeocodeRateThrottle

    rates = {"geocode": "1/min", "analyze": "20/min", "heatmap": "20/min"}
    factory = APIRequestFactory()
    with _reload_drf_settings(rates, num_proxies=1):
        reload_api_settings(setting="REST_FRAMEWORK", value=None)
        throttle = GeocodeRateThrottle()

        req_single = factory.get("/api/geocode?q=Denver", HTTP_X_FORWARDED_FOR="203.0.113.42")
        req_spoofed_chain = factory.get(
            "/api/geocode?q=Denver",
            HTTP_X_FORWARDED_FOR="198.51.100.7, 10.0.0.5, 203.0.113.42",
        )
        assert throttle.get_ident(req_single) == "203.0.113.42"
        assert throttle.get_ident(req_spoofed_chain) == "203.0.113.42"

        client = APIClient()
        place = Place(lat=39.74, lng=-104.99, name="Denver, CO")
        with patch("trips.views.suggest_places", return_value=[place]):
            first = client.get("/api/geocode?q=Denver", HTTP_X_FORWARDED_FOR="203.0.113.42")
            second_with_extra_xff = client.get(
                "/api/geocode?q=Denver",
                HTTP_X_FORWARDED_FOR="198.51.100.7, 10.0.0.5, 203.0.113.42",
            )
        assert first.status_code == 200
        assert second_with_extra_xff.status_code == 429
