"""Tests for /api/health endpoints."""

import pytest
from django.test import Client


@pytest.mark.parametrize("path", ["/api/health", "/api/health/"])
def test_health_endpoints_return_200(path: str):
    client = Client()
    response = client.get(path)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
