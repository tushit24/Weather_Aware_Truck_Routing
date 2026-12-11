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
METNO_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
METNO_USER_AGENT = (
    "WeatherAwareTruckRouting/1.0 "
    "(https://github.com/tushit24/Weather_Aware_Truck_Routing)"
)
METNO_TILE_DEG = 0.35
MPS_TO_MPH = 2.23693629
MM_PER_INCH = 25.4
METNO_SNOW_LIQUID_RATIO = 10.0
OPEN_METEO_COOLDOWN_KEY = "openmeteo_429_cooldown_v1"
OPEN_METEO_COOLDOWN_SECONDS = 120

WEATHER_TIMEOUT_SECONDS = (5.0, 10.0)
WEATHER_CACHE_TTL_SECONDS = 1800  # 30 minutes
OPEN_METEO_BATCH_SIZE = 50
OPEN_METEO_FORECAST_DAYS = 16
CM_PER_INCH = 2.54

# Do not retry HTTP 429 for Open-Meteo: on shared/rate-limited IPs it indicates quota
# exhaustion and should fall back immediately without blocking workers.
_session = create_retry_session(
    total_retries=1,
    status_forcelist=(500, 502, 503, 504),
    respect_retry_after_header=False,
)

_metno_session = create_retry_session(
    total_retries=1,
    status_forcelist=(500, 502, 503, 504),
    respect_retry_after_header=False,
)
_metno_session.headers.update({"User-Agent": METNO_USER_AGENT})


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


def _metno_tile(lat_r: float, lng_r: float) -> tuple[float, float]:
    t_lat = round(round(lat_r / METNO_TILE_DEG) * METNO_TILE_DEG, 2)
    t_lng = round(round(lng_r / METNO_TILE_DEG) * METNO_TILE_DEG, 2)
    return (max(-89.9, min(89.9, t_lat)), max(-179.9, min(179.9, t_lng)))


def _metno_tile_cache_key(tile_lat: float, tile_lng: float) -> str:
    return f"metno_tile_v1_{tile_lat:.2f}_{tile_lng:.2f}"


def _parse_metno_timeseries(
    payload: dict,
) -> tuple[dict[int, HourlyWeather], int | None, HourlyWeather | None]:
    series = (payload.get("properties") or {}).get("timeseries") or []
    parsed: list[tuple[int, float, float, float]] = []

    for entry in series:
        raw_time = entry.get("time")
        data = entry.get("data") or {}
        instant = (data.get("instant") or {}).get("details") or {}
        if not raw_time or "wind_speed" not in instant:
            continue

        dt = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
        ts = int(dt.astimezone(UTC).timestamp())
        wind_mph = max(0.0, float(instant.get("wind_speed") or 0.0) * MPS_TO_MPH)
        raw_temp = instant.get("air_temperature")
        air_temp_c = float(raw_temp) if raw_temp is not None else 10.0

        next_1 = data.get("next_1_hours")
        next_6 = data.get("next_6_hours")
        if next_1:
            precip_mm = float((next_1.get("details") or {}).get("precipitation_amount") or 0.0)
            sym = str((next_1.get("summary") or {}).get("symbol_code") or "").lower()
        elif next_6:
            precip_mm = float((next_6.get("details") or {}).get("precipitation_amount") or 0.0) / 6.0
            sym = str((next_6.get("summary") or {}).get("symbol_code") or "").lower()
        else:
            precip_mm = 0.0
            sym = ""

        precip_in_hr = max(0.0, precip_mm / MM_PER_INCH)
        if "snow" in sym or (precip_in_hr > 0.0 and air_temp_c <= 0.0 and "rain" not in sym):
            next_rain, next_snow = 0.0, precip_in_hr * METNO_SNOW_LIQUID_RATIO
        elif "sleet" in sym:
            next_rain = precip_in_hr * 0.5
            next_snow = precip_in_hr * 0.5 * METNO_SNOW_LIQUID_RATIO
        else:
            next_rain, next_snow = precip_in_hr, 0.0

        parsed.append((ts, wind_mph, next_rain, next_snow))

    if not parsed:
        return {}, None, None

    hourly_map: dict[int, HourlyWeather] = {}
    prev_rain, prev_snow = parsed[0][2], parsed[0][3]

    for idx, (t0, w0, next_rain, next_snow) in enumerate(parsed):
        rain_at_t0 = prev_rain if idx > 0 else next_rain
        snow_at_t0 = prev_snow if idx > 0 else next_snow
        hourly_map[t0] = HourlyWeather(
            wind_mph=w0,
            rain_in_hr=rain_at_t0,
            snow_in_hr=snow_at_t0,
        )

        if idx + 1 < len(parsed):
            t1, w1, _, _ = parsed[idx + 1]
            span_hours = max(1, (t1 - t0) // 3600)
            for step in range(1, span_hours):
                alpha = step / span_hours
                h_ts = t0 + step * 3600
                hourly_map[h_ts] = HourlyWeather(
                    wind_mph=w0 + alpha * (w1 - w0),
                    rain_in_hr=next_rain,
                    snow_in_hr=next_snow,
                )
        prev_rain, prev_snow = next_rain, next_snow

    last_ts = max(hourly_map)
    return hourly_map, last_ts, hourly_map[last_ts]


def _fetch_single_metno_tile(
    tile: tuple[float, float],
) -> tuple[tuple[float, float], dict[int, HourlyWeather], int | None, HourlyWeather | None]:
    tile_lat, tile_lng = tile
    try:
        response = _metno_session.get(
            METNO_URL,
            params={"lat": f"{tile_lat:.2f}", "lon": f"{tile_lng:.2f}"},
            timeout=WEATHER_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        raise UpstreamAPIError(
            "MET Norway backup weather request timed out.",
            code="weather_timeout",
            status_code=504,
        ) from None
    except requests.RequestException as exc:
        raise UpstreamAPIError(
            f"MET Norway backup weather request failed ({type(exc).__name__}).",
            code="weather_failed",
            status_code=502,
        ) from None

    if response.status_code != 200:
        raise UpstreamAPIError(
            f"MET Norway backup returned HTTP {response.status_code}.",
            code="weather_http_error",
            status_code=429 if response.status_code == 429 else 502,
        )

    try:
        hourly_map, last_ts, last_hw = _parse_metno_timeseries(response.json())
    except (ValueError, KeyError, TypeError, IndexError):
        raise UpstreamAPIError(
            "MET Norway returned malformed weather JSON.",
            code="weather_invalid_response",
            status_code=502,
        ) from None

    if not hourly_map:
        raise UpstreamAPIError(
            "MET Norway returned empty forecast timeseries.",
            code="weather_invalid_response",
            status_code=502,
        )
    return tile, hourly_map, last_ts, last_hw


def _fetch_metno_fallback(
    coords: Sequence[tuple[float, float]],
    needed_hours_by_coord: dict[tuple[float, float], set[int]],
) -> None:
    if not coords:
        return

    coords_by_tile: dict[tuple[float, float], list[tuple[float, float]]] = {}
    for coord in coords:
        tile = _metno_tile(coord[0], coord[1])
        coords_by_tile.setdefault(tile, []).append(coord)

    tile_keys = [_metno_tile_cache_key(t[0], t[1]) for t in coords_by_tile]
    cached_tiles = cache.get_many(tile_keys)

    tile_results: dict[
        tuple[float, float],
        tuple[dict[int, HourlyWeather], int | None, HourlyWeather | None],
    ] = {}
    missing_tiles: list[tuple[float, float]] = []

    for tile in coords_by_tile:
        hit = cached_tiles.get(_metno_tile_cache_key(tile[0], tile[1]))
        if hit is not None:
            tile_results[tile] = hit
        else:
            missing_tiles.append(tile)

    if missing_tiles:
        tile_cache_updates: dict[str, object] = {}
        with ThreadPoolExecutor(max_workers=min(6, len(missing_tiles))) as executor:
            futures = [executor.submit(_fetch_single_metno_tile, t) for t in missing_tiles]
            for future in futures:
                tile, hourly_map, last_ts, last_hw = future.result()
                entry = (hourly_map, last_ts, last_hw)
                tile_results[tile] = entry
                tile_cache_updates[_metno_tile_cache_key(tile[0], tile[1])] = entry
        if tile_cache_updates:
            cache.set_many(tile_cache_updates, timeout=WEATHER_CACHE_TTL_SECONDS)

    coord_cache_updates: dict[str, object] = {}
    for tile, coord_list in coords_by_tile.items():
        hourly_map, last_ts, last_hw = tile_results[tile]
        first_ts = min(hourly_map)
        for lat_r, lng_r in coord_list:
            for hour_ts in needed_hours_by_coord.get((lat_r, lng_r), ()):
                hw = hourly_map.get(hour_ts)
                if hw is None and 0 < first_ts - hour_ts <= 7200:
                    hw = hourly_map[first_ts]
                if hw is not None:
                    coord_cache_updates[_cache_key(lat_r, lng_r, hour_ts)] = hw
            if last_ts is not None and last_hw is not None:
                coord_cache_updates[_last_hour_cache_key(lat_r, lng_r)] = (last_ts, last_hw)

    if coord_cache_updates:
        cache.set_many(coord_cache_updates, timeout=WEATHER_CACHE_TTL_SECONDS)


def fetch_weather_batch(
    points_with_etas: Sequence[tuple[Place, datetime]],
    *,
    resilient: bool = False,
) -> list[str]:
    """Batch-fetch and cache hourly weather data for all (Place, ETA) pairs.

    Uses Open-Meteo as primary provider; when Open-Meteo returns HTTP 429
    (quota exhaustion), automatically falls back to MET Norway locationforecast
    0.35-degree cached tiles. When ``resilient=True``, failed chunks are returned
    as warnings while cached/partial data remains available.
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

    warnings: list[str] = []
    fallback_coords: list[tuple[float, float]] = []

    if cache.get(OPEN_METEO_COOLDOWN_KEY):
        fallback_coords = list(missing_coords)
    else:
        date_window = _compute_date_window(missing_hours)
        chunks = [
            missing_coords[i : i + OPEN_METEO_BATCH_SIZE]
            for i in range(0, len(missing_coords), OPEN_METEO_BATCH_SIZE)
        ]

        for idx, chunk in enumerate(chunks):
            try:
                _fetch_open_meteo_chunk(chunk, needed_hours_by_coord, date_window)
            except UpstreamAPIError as exc:
                if exc.code == "weather_rate_limited":
                    cache.set(
                        OPEN_METEO_COOLDOWN_KEY,
                        True,
                        timeout=OPEN_METEO_COOLDOWN_SECONDS,
                    )
                    for rem_chunk in chunks[idx:]:
                        fallback_coords.extend(rem_chunk)
                    break
                if not resilient:
                    raise
                if exc.message not in warnings:
                    warnings.append(exc.message)

    if fallback_coords:
        try:
            _fetch_metno_fallback(fallback_coords, needed_hours_by_coord)
        except UpstreamAPIError as exc:
            if not resilient:
                raise
            fallback_msg = f"Open-Meteo returned HTTP 429; backup failed ({exc.message})."
            if fallback_msg not in warnings:
                warnings.append(fallback_msg)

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
