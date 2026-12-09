"""Open-Meteo weather client with coordinate batching, caching, and ETA interpolation."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import math
from typing import Sequence

from django.core.cache import cache
import requests

from .errors import UpstreamAPIError
from .geocoding import Place
from .http import create_retry_session

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = 15.0
WEATHER_CACHE_TTL_SECONDS = 1800
OPEN_METEO_BATCH_SIZE = 50
OPEN_METEO_FORECAST_DAYS = 16
CM_PER_INCH = 2.54

_session = create_retry_session()


@dataclass(frozen=True)
class HourlyWeather:
    """Weather conditions at a specific location and time."""

    wind_mph: float
    rain_in_hr: float
    snow_in_hr: float

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


def _round_coord(place: Place) -> tuple[float, float]:
    return (round(place.lat, 2), round(place.lng, 2))


def _cache_key(lat_r: float, lng_r: float, hour_ts: int) -> str:
    return f"openmeteo_v1_{lat_r:.2f}_{lng_r:.2f}_{hour_ts}"


def _to_utc_timestamp(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.timestamp()


def _bracketing_hours(eta: datetime) -> tuple[int, int, float]:
    eta_ts = _to_utc_timestamp(eta)
    floor_hour = int(math.floor(eta_ts / 3600.0) * 3600)
    alpha = (eta_ts - floor_hour) / 3600.0
    ceil_hour = floor_hour if alpha == 0.0 else floor_hour + 3600
    return floor_hour, ceil_hour, alpha


def _fetch_open_meteo_chunk(
    coords: Sequence[tuple[float, float]],
    target_hours_by_coord: dict[tuple[float, float], set[int]] | None = None,
) -> None:
    params = {
        "latitude": ",".join(f"{lat:.2f}" for lat, _ in coords),
        "longitude": ",".join(f"{lng:.2f}" for _, lng in coords),
        "hourly": "wind_speed_10m,rain,showers,snowfall",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timeformat": "unixtime",
        "timezone": "UTC",
        "forecast_days": OPEN_METEO_FORECAST_DAYS,
    }

    try:
        response = _session.get(
            OPEN_METEO_URL,
            params=params,
            timeout=WEATHER_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        raise UpstreamAPIError(
            "Open-Meteo weather request timed out.",
            code="weather_timeout",
            status_code=504,
        ) from None
    except requests.RequestException as exc:
        raise UpstreamAPIError(
            f"Open-Meteo weather request failed ({type(exc).__name__}).",
            code="weather_failed",
            status_code=502,
        ) from None

    if response.status_code != 200:
        raise UpstreamAPIError(
            f"Open-Meteo returned HTTP {response.status_code}.",
            code="weather_http_error",
            status_code=502,
        )

    try:
        payload = response.json()
        entries = payload if isinstance(payload, list) else [payload]
        if len(entries) != len(coords):
            raise UpstreamAPIError(
                "Open-Meteo batch response count did not match requested coordinates.",
                code="weather_invalid_response",
                status_code=502,
            )

        cache_updates: dict[str, HourlyWeather] = {}
        for (lat_r, lng_r), entry in zip(coords, entries):
            hourly = entry.get("hourly") or {}
            units = entry.get("hourly_units") or {}
            snow_divisor = CM_PER_INCH if units.get("snowfall") == "cm" else 1.0
            allowed_hours = (
                target_hours_by_coord.get((lat_r, lng_r))
                if target_hours_by_coord is not None
                else None
            )

            times = hourly.get("time") or []
            winds = hourly.get("wind_speed_10m") or []
            rains = hourly.get("rain") or []
            showers = hourly.get("showers") or []
            snows = hourly.get("snowfall") or []

            for i, raw_ts in enumerate(times):
                hour_ts = int(raw_ts)
                if allowed_hours is not None and hour_ts not in allowed_hours:
                    continue
                wind_val = float(winds[i] or 0.0) if i < len(winds) else 0.0
                rain_val = float(rains[i] or 0.0) if i < len(rains) else 0.0
                shower_val = float(showers[i] or 0.0) if i < len(showers) else 0.0
                snow_raw = float(snows[i] or 0.0) if i < len(snows) else 0.0

                cache_updates[_cache_key(lat_r, lng_r, hour_ts)] = HourlyWeather(
                    wind_mph=max(0.0, wind_val),
                    rain_in_hr=max(0.0, rain_val + shower_val),
                    snow_in_hr=max(0.0, snow_raw / snow_divisor),
                )

        if cache_updates:
            cache.set_many(cache_updates, timeout=WEATHER_CACHE_TTL_SECONDS)
    except UpstreamAPIError:
        raise
    except (ValueError, KeyError, TypeError, IndexError):
        raise UpstreamAPIError(
            "Open-Meteo returned malformed weather JSON.",
            code="weather_invalid_response",
            status_code=502,
        ) from None


def fetch_weather_batch(points_with_etas: Sequence[tuple[Place, datetime]]) -> None:
    """Batch-fetch and cache hourly Open-Meteo data for all (Place, ETA) pairs."""
    if not points_with_etas:
        return

    needed_hours_by_coord: dict[tuple[float, float], set[int]] = {}
    for place, eta in points_with_etas:
        coord = _round_coord(place)
        floor_h, ceil_h, _ = _bracketing_hours(eta)
        hours = needed_hours_by_coord.setdefault(coord, set())
        hours.add(floor_h)
        hours.add(ceil_h)

    all_keys = [
        _cache_key(lat_r, lng_r, hour_ts)
        for (lat_r, lng_r), hours in needed_hours_by_coord.items()
        for hour_ts in hours
    ]
    cached = cache.get_many(all_keys)

    missing_coords = [
        (lat_r, lng_r)
        for (lat_r, lng_r), hours in needed_hours_by_coord.items()
        if any(_cache_key(lat_r, lng_r, h) not in cached for h in hours)
    ]
    if not missing_coords:
        return

    chunks = [
        missing_coords[i : i + OPEN_METEO_BATCH_SIZE]
        for i in range(0, len(missing_coords), OPEN_METEO_BATCH_SIZE)
    ]
    if len(chunks) == 1:
        _fetch_open_meteo_chunk(chunks[0], needed_hours_by_coord)
        return

    with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as executor:
        futures = [
            executor.submit(_fetch_open_meteo_chunk, chunk, needed_hours_by_coord)
            for chunk in chunks
        ]
        for future in futures:
            future.result()


def get_weather_at(point: Place, eta: datetime) -> HourlyWeather:
    """Return linearly interpolated HourlyWeather at ``point`` and ``eta``."""
    lat_r, lng_r = _round_coord(point)
    floor_h, ceil_h, alpha = _bracketing_hours(eta)

    key_0 = _cache_key(lat_r, lng_r, floor_h)
    key_1 = _cache_key(lat_r, lng_r, ceil_h)
    w0 = cache.get(key_0)
    w1 = cache.get(key_1) if ceil_h != floor_h else w0

    if w0 is None or w1 is None:
        fetch_weather_batch([(point, eta)])
        w0 = cache.get(key_0)
        w1 = cache.get(key_1) if ceil_h != floor_h else w0

    if w0 is None or w1 is None:
        raise UpstreamAPIError(
            "Weather forecast does not cover the requested checkpoint ETA.",
            code="weather_horizon_unavailable",
            status_code=502,
        )

    if alpha == 0.0 or ceil_h == floor_h:
        return w0

    return HourlyWeather(
        wind_mph=w0.wind_mph + alpha * (w1.wind_mph - w0.wind_mph),
        rain_in_hr=w0.rain_in_hr + alpha * (w1.rain_in_hr - w0.rain_in_hr),
        snow_in_hr=w0.snow_in_hr + alpha * (w1.snow_in_hr - w0.snow_in_hr),
    )
