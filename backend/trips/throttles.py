"""Proxy-aware per-IP DRF rate throttles for trip API endpoints.

Note: Counters are stored in Django's configured cache backend (LocMemCache in
this single-worker setup, so counters are per-process and non-shared across
multiple workers). Configure NUM_PROXIES for reverse-proxy X-Forwarded-For
client IP extraction.
"""

from django.core.exceptions import ImproperlyConfigured
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle


class ClientIPRateThrottle(SimpleRateThrottle):
    """Per-IP throttle reading rates dynamically so test overrides apply cleanly."""

    def get_rate(self):
        rates = api_settings.DEFAULT_THROTTLE_RATES or {}
        if not self.scope or self.scope not in rates:
            raise ImproperlyConfigured(f"No default throttle rate set for '{self.scope}' scope")
        return rates[self.scope]

    def get_cache_key(self, request, view):
        ident = self.get_ident(request)
        if not ident:
            return None
        return self.cache_format % {"scope": self.scope, "ident": ident}


class GeocodeRateThrottle(ClientIPRateThrottle):
    scope = "geocode"


class AnalyzeRateThrottle(ClientIPRateThrottle):
    scope = "analyze"


class HeatmapRateThrottle(ClientIPRateThrottle):
    scope = "heatmap"
