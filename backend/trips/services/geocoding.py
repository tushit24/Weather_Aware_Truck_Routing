"""Mapbox forward-geocoding service with US focus, proximity, retries, and caching."""

import hashlib
import math
import os
import re
from dataclasses import asdict, dataclass
from urllib.parse import quote

import requests
from django.core.cache import cache

from .errors import (
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
    UpstreamAPIError,
)
from .http import create_retry_session

MAPBOX_GEOCODE_URL = "https://api.mapbox.com/geocoding/v5/mapbox.places/{query}.json"
GEOCODE_TIMEOUT_SECONDS = 10.0
GEOCODE_CACHE_TTL_SECONDS = 3600
MIN_GEOCODE_QUERY_LENGTH = 3

_NUMERIC_TOKEN_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_session = create_retry_session()


@dataclass(frozen=True)
class Place:
    """Validated geographic location used at service boundaries."""

    lat: float
    lng: float
    name: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.lat, bool) or isinstance(self.lng, bool):
            raise InvalidInputError(
                "Coordinates must be numeric.",
                code="invalid_coordinates",
            )
        try:
            lat_val = float(self.lat)
            lng_val = float(self.lng)
        except (TypeError, ValueError) as exc:
            raise InvalidInputError(
                "Coordinates must be numeric.",
                code="invalid_coordinates",
            ) from exc

        if not (math.isfinite(lat_val) and math.isfinite(lng_val)):
            raise InvalidInputError(
                "Coordinates must be finite numbers.",
                code="invalid_coordinates",
            )
        if not (-90.0 <= lat_val <= 90.0 and -180.0 <= lng_val <= 180.0):
            raise InvalidInputError(
                f"Coordinates out of range: lat={lat_val}, lng={lng_val}.",
                code="invalid_coordinates",
            )
        object.__setattr__(self, "lat", lat_val)
        object.__setattr__(self, "lng", lng_val)

    def to_lng_lat(self) -> list[float]:
        """Convert to [lng, lat] for Mapbox and geometry helpers."""
        return [self.lng, self.lat]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _get_mapbox_token() -> str:
    token = os.environ.get("MAPBOX_TOKEN", "").strip()
    if not token:
        raise ConfigurationError("MAPBOX_TOKEN environment variable is not configured.")
    return token


def _is_numeric_or_nan_token(token: str) -> bool:
    lowered = token.lower()
    return bool(_NUMERIC_TOKEN_RE.match(token)) or lowered in {"nan", "+nan", "-nan", "inf", "+inf", "-inf"}


def parse_coordinate_string(raw: str) -> Place:
    """Strictly parse and validate a 'lat,lng' coordinate string into a Place."""
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 2 or not all(parts):
        raise InvalidInputError(
            "Coordinate string must be in 'lat,lng' format.",
            code="invalid_coordinates",
        )
    try:
        lat = float(parts[0])
        lng = float(parts[1])
    except ValueError as exc:
        raise InvalidInputError(
            "Coordinate string must contain valid numbers in 'lat,lng' format.",
            code="invalid_coordinates",
        ) from exc
    return Place(lat=lat, lng=lng, name=f"{lat:.5f}, {lng:.5f}")


def _maybe_parse_coordinate_input(raw: str) -> Place | None:
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) == 1:
        if _is_numeric_or_nan_token(parts[0]):
            raise InvalidInputError(
                "Ambiguous numeric coordinate string; provide 'lat,lng' or a place name.",
                code="invalid_coordinates",
            )
        return None

    if _is_numeric_or_nan_token(parts[0]):
        return parse_coordinate_string(raw)

    return None


def suggest_places(
    query: str,
    limit: int = 5,
    proximity: Place | None = None,
) -> list[Place]:
    """Return US-focused Mapbox autocomplete Place suggestions for ``query``."""
    cleaned = query.strip()
    if not cleaned:
        raise InvalidInputError("Query parameter 'q' is required.", code="missing_query")
    if len(cleaned) < MIN_GEOCODE_QUERY_LENGTH:
        raise InvalidInputError(
            f"Query must be at least {MIN_GEOCODE_QUERY_LENGTH} characters.",
            code="query_too_short",
        )
    if limit < 1 or limit > 10:
        raise InvalidInputError("limit must be between 1 and 10.", code="invalid_limit")
    if proximity is not None and not isinstance(proximity, Place):
        raise InvalidInputError("proximity must be a Place instance.", code="invalid_coordinates")

    prox_key = f"{proximity.lng:.4f},{proximity.lat:.4f}" if proximity else "none"
    query_hash = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()[:32]
    cache_key = f"mapbox_geocode_v2_{limit}_{prox_key}_{query_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    token = _get_mapbox_token()
    url = MAPBOX_GEOCODE_URL.format(query=quote(cleaned, safe=""))
    params: dict[str, object] = {
        "access_token": token,
        "country": "us",
        "autocomplete": "true",
        "limit": limit,
        "types": "place,locality,postcode,address,poi",
    }
    if proximity is not None:
        params["proximity"] = f"{proximity.lng},{proximity.lat}"

    try:
        response = _session.get(url, params=params, timeout=GEOCODE_TIMEOUT_SECONDS)
    except requests.Timeout:
        raise UpstreamAPIError(
            "Mapbox geocoding request timed out.",
            code="geocoding_timeout",
            status_code=504,
        ) from None
    except requests.RequestException as exc:
        raise UpstreamAPIError(
            f"Mapbox geocoding request failed ({type(exc).__name__}).",
            code="geocoding_failed",
            status_code=502,
        ) from None

    if response.status_code != 200:
        raise UpstreamAPIError(
            f"Mapbox geocoding returned HTTP {response.status_code}.",
            code="geocoding_http_error",
            status_code=502,
        )

    try:
        payload = response.json()
        features = payload.get("features", [])
        suggestions: list[Place] = []
        for feature in features:
            center = feature.get("center") or feature.get("geometry", {}).get("coordinates")
            if not center or len(center) < 2:
                continue
            place_name = str(feature.get("place_name") or feature.get("text") or "").strip()
            if not place_name:
                continue
            suggestions.append(
                Place(
                    lat=float(center[1]),
                    lng=float(center[0]),
                    name=place_name,
                )
            )
    except (ValueError, KeyError, TypeError) as exc:
        raise UpstreamAPIError(
            "Mapbox geocoding returned malformed JSON.",
            code="geocoding_invalid_response",
            status_code=502,
        ) from exc

    cache.set(cache_key, suggestions, timeout=GEOCODE_CACHE_TTL_SECONDS)
    return suggestions


def resolve_place(place: str) -> Place:
    """Resolve a US place string (or validated 'lat,lng' pair) to a Place."""
    cleaned = place.strip()
    if not cleaned:
        raise InvalidInputError("Location string cannot be empty.", code="invalid_location")

    explicit = _maybe_parse_coordinate_input(cleaned)
    if explicit is not None:
        return explicit

    suggestions = suggest_places(cleaned, limit=1)
    if not suggestions:
        raise NotFoundError(
            f"No matching US location found for '{cleaned}'.",
            code="place_not_found",
        )
    return suggestions[0]
