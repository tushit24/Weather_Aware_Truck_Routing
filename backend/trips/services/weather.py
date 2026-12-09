"""Open-Meteo weather client with coordinate batching, caching, and ETA interpolation."""

import logging
import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import requests
from django.core.cache import cache

from .errors import InvalidInputError, UpstreamAPIError
from .geocoding import Place
from .http import create_retry_session

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = (5.0, 10.0)
WEATHER_CACHE_TTL_SECONDS = 1800  # 30 minutes
OPEN_METEO_BATCH_SIZE = 50
OPEN_METEO_FORECAST_DAYS = 16
CM_PER_INCH = 2.54

# Do not retry HTTP 429 for Open-Meteo: on shared cloud IPs it indicates quota
# exhaustion and should degrade gracefully to weather_available=False immediately.
_session = create_retry_session(
    total_retries=1,
    status_forcelist=(500, 502, 503, 504),
    respect_retry_after_header=False,
)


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


def _last_hour_cache_key(lat_r: float, lng_r: float) -> str:
    return f"openmeteo_last_v1_{lat_r:.2f}_{lng_r:.2f}"


def _to_utc_timestamp(dt: datetime) -> float:
    if dt.tzinfo is None:
        raise InvalidInputError(
            "Weather lookup datetime must be timezone-aware.",
            code="invalid_datetime",
        )
    return dt.astimezone(UTC).timestamp()


def _bracketing_hours(eta: datetime) -> tuple[int, int, float, float]:
    eta_ts = _to_utc_timestamp(eta)
    floor_hour = int(math.floor(eta_ts / 3600.0) * 3600)
    alpha = (eta_ts - floor_hour) / 3600.0
    ceil_hour = floor_hour if alpha == 0.0 else floor_hour + 3600
    return floor_hour, ceil_hour, alpha, eta_ts


def _compute_date_window(all_hours: Sequence[int]) -> tuple[str, str]:
    now_date = datetime.now(UTC).date()
    min_allowed = now_date - timedelta(days=1)
    max_allowed = now_date + timedelta(days=OPEN_METEO_FORECAST_DAYS - 1)

    req_start = datetime.fromtimestamp(min(all_hours), tz=UTC).date()
    req_end = datetime.fromtimestamp(max(all_hours), tz=UTC).date()

    start_date = max(min_allowed, min(req_start, max_allowed))
    end_date = max(start_date, min(req_end, max_allowed))
    return start_date.strftime("%Y-%m-%d"), end_date.strftime("%Y-%m-%d")


def _fetch_open_meteo_chunk(
    coords: Sequence[tuple[float, float]],
    target_hours_by_coord: dict[tuple[float, float], set[int]] | None = None,
    date_window: tuple[str, str] | None = None,
) -> None:
    params: dict[str, object] = {
        "latitude": ",".join(f"{lat:.2f}" for lat, _ in coords),
        "longitude": ",".join(f"{lng:.2f}" for _, lng in coords),
        "hourly": "wind_speed_10m,rain,showers,snowfall",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timeformat": "unixtime",
        "timezone": "UTC",
    }
    if date_window is not None:
        params["start_date"] = date_window[0]
        params["end_date"] = date_window[1]
    else:
        params["forecast_days"] = OPEN_METEO_FORECAST_DAYS

    try:
        response = _session.get(
            OPEN_METEO_URL,
            params=params,
            timeout=WEATHER_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        logger.warning("Open-Meteo weather request timed out (coords=%d)", len(coords))
        raise UpstreamAPIError(
            "Open-Meteo weather request timed out.",
            code="weather_timeout",
            status_code=504,
        ) from None
    except requests.RequestException as exc:
        logger.warning(
            "Open-Meteo weather request failed (%s, coords=%d)",
            type(exc).__name__,
            len(coords),
        )
        raise UpstreamAPIError(
            f"Open-Meteo weather request failed ({type(exc).__name__}).",
            code="weather_failed",
            status_code=502,
        ) from None

    if response.status_code != 200:
        logger.warning(
            "Open-Meteo returned HTTP %s (coords=%d)",
            response.status_code,
            len(coords),
        )
        raise UpstreamAPIError(
            f"Open-Meteo returned HTTP {response.status_code}.",
            code="weather_rate_limited" if response.status_code == 429 else "weather_http_error",
            status_code=429 if response.status_code == 429 else 502,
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

        cache_updates: dict[str, object] = {}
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

            last_hour_ts: int | None = None
            last_weather: HourlyWeather | None = None

            for i, raw_ts in enumerate(times):
                hour_ts = int(raw_ts)
                wind_val = float(winds[i] or 0.0) if i < len(winds) else 0.0
                rain_val = float(rains[i] or 0.0) if i < len(rains) else 0.0
                shower_val = float(showers[i] or 0.0) if i < len(showers) else 0.0
                snow_raw = float(snows[i] or 0.0) if i < len(snows) else 0.0

                hw = HourlyWeather(
                    wind_mph=max(0.0, wind_val),
                    rain_in_hr=max(0.0, rain_val + shower_val),
                    snow_in_hr=max(0.0, snow_raw / snow_divisor),
                )
                last_hour_ts = hour_ts
                last_weather = hw

                if allowed_hours is None or hour_ts in allowed_hours:
                    cache_updates[_cache_key(lat_r, lng_r, hour_ts)] = hw

            end_date_limit_ts = (
                int(
                    datetime.strptime(date_window[1], "%Y-%m-%d")
                    .replace(tzinfo=UTC)
                    .timestamp()
                )
                + 23 * 3600
                if date_window is not None
                else None
            )
            max_horizon_date = datetime.now(UTC).date() + timedelta(
                days=OPEN_METEO_FORECAST_DAYS - 1
            )
            is_full_horizon_request = (
                date_window is None
                or date_window[1] >= max_horizon_date.strftime("%Y-%m-%d")
            )

            if last_hour_ts is not None and last_weather is not None and (
                is_full_horizon_request
                or (end_date_limit_ts is not None and last_hour_ts < end_date_limit_ts)
            ):
                cache_updates[_last_hour_cache_key(lat_r, lng_r)] = (last_hour_ts, last_weather)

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


def fetch_weather_batch(
    points_with_etas: Sequence[tuple[Place, datetime]],
    *,
    resilient: bool = False,
) -> list[str]:
    """Batch-fetch and cache hourly Open-Meteo data for all (Place, ETA) pairs.

    When ``resilient=True``, failed chunks are logged and returned as warnings
    while successful and cached chunks remain available.
    """
    if not points_with_etas:
        return []

    needed_hours_by_coord: dict[tuple[float, float], set[int]] = {}
    for place, eta in points_with_etas:
        coord = _round_coord(place)
        floor_h, ceil_h, _, _ = _bracketing_hours(eta)
        hours = needed_hours_by_coord.setdefault(coord, set())
        hours.add(floor_h)
        hours.add(ceil_h)

    all_keys = [
        _cache_key(lat_r, lng_r, hour_ts)
        for (lat_r, lng_r), hours in needed_hours_by_coord.items()
        for hour_ts in hours
    ]
    last_keys = [
        _last_hour_cache_key(lat_r, lng_r)
        for (lat_r, lng_r) in needed_hours_by_coord
    ]
    cached = cache.get_many([*all_keys, *last_keys])

    missing_coords: list[tuple[float, float]] = []
    missing_hours: list[int] = []
    for (lat_r, lng_r), hours in needed_hours_by_coord.items():
        if all(_cache_key(lat_r, lng_r, h) in cached for h in hours):
            continue
        last_entry = cached.get(_last_hour_cache_key(lat_r, lng_r))
        if last_entry is not None and max(hours) > last_entry[0]:
            continue
        missing_coords.append((lat_r, lng_r))
        missing_hours.extend(hours)

    if not missing_coords:
        return []

    date_window = _compute_date_window(missing_hours)
    chunks = [
        missing_coords[i : i + OPEN_METEO_BATCH_SIZE]
        for i in range(0, len(missing_coords), OPEN_METEO_BATCH_SIZE)
    ]

    warnings: list[str] = []
    if len(chunks) == 1:
        try:
            _fetch_open_meteo_chunk(chunks[0], needed_hours_by_coord, date_window)
        except UpstreamAPIError as exc:
            if not resilient:
                raise
            warnings.append(exc.message)
        return warnings

    with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as executor:
        futures = [
            executor.submit(
                _fetch_open_meteo_chunk, chunk, needed_hours_by_coord, date_window
            )
            for chunk in chunks
        ]
        for future in futures:
            try:
                future.result()
            except UpstreamAPIError as exc:
                if not resilient:
                    raise
                if exc.message not in warnings:
                    warnings.append(exc.message)
    return warnings


def get_cached_weather_at(
    point: Place,
    eta: datetime,
) -> tuple[HourlyWeather | None, bool]:
    """Read weather from cache only (no network calls) with horizon clamping."""
    lat_r, lng_r = _round_coord(point)
    floor_h, ceil_h, alpha, eta_ts = _bracketing_hours(eta)

    key_0 = _cache_key(lat_r, lng_r, floor_h)
    key_1 = _cache_key(lat_r, lng_r, ceil_h)
    w0 = cache.get(key_0)
    w1 = cache.get(key_1) if ceil_h != floor_h else w0

    if w0 is None or w1 is None:
        last_entry = cache.get(_last_hour_cache_key(lat_r, lng_r))
        if last_entry is not None and eta_ts > last_entry[0]:
            return last_entry[1], True
        return None, False

    if alpha == 0.0 or ceil_h == floor_h:
        return w0, False

    return (
        HourlyWeather(
            wind_mph=w0.wind_mph + alpha * (w1.wind_mph - w0.wind_mph),
            rain_in_hr=w1.rain_in_hr,
            snow_in_hr=w1.snow_in_hr,
        ),
        False,
    )


def get_weather_with_status(point: Place, eta: datetime) -> tuple[HourlyWeather, bool]:
    """Return ``(HourlyWeather, beyond_horizon)`` at ``point`` and ``eta``.

    - ``wind_mph`` is linearly interpolated between bracketing hourly
      timestamps (instantaneous value at each hour).
    - ``rain_in_hr`` and ``snow_in_hr`` are accumulated over the preceding hour
      in Open-Meteo, so they use the hourly timestamp covering ``eta`` (the
      next timestamp ``>= eta``).
    - If ``eta`` extends past the last available forecast hour, clamps to the
      last available forecast value and returns ``beyond_horizon=True``.
    """
    weather, beyond = get_cached_weather_at(point, eta)
    if weather is not None:
        return weather, beyond

    fetch_weather_batch([(point, eta)])
    weather, beyond = get_cached_weather_at(point, eta)
    if weather is not None:
        return weather, beyond

    raise UpstreamAPIError(
        "Weather forecast does not cover the requested checkpoint ETA.",
        code="weather_horizon_unavailable",
        status_code=502,
    )


def get_weather_at(point: Place, eta: datetime) -> HourlyWeather:
    """Return HourlyWeather at ``point`` and ``eta``."""
    weather, _ = get_weather_with_status(point, eta)
    return weather
