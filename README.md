# Weather-Aware Truck Routing

Compare up to three US truck driving corridors for departure-to-arrival weather hazards, combining Mapbox driving routes, Open-Meteo hourly forecasts interpolated by checkpoint ETA, load-weight wind escalation rules, and a client-scrubbable 0–48h corridor risk heatmap.

## Repository Layout

- `backend/` — Django + Django REST Framework API (`trips` app), pure risk/geometry/sampling/recommendation services, and pytest suite.
- `frontend/` — Vite + React + TypeScript + Tailwind CSS UI with lazy-loaded Mapbox GL JS (`react-map-gl`) map and 0–48h heatmap slider.
- `docs/SPEC.md` — Product specification, risk thresholds, load rules, and ranking criteria.
- `scripts/` — One-off live diagnostic scripts (`live_check_routes.py`, `check_heatmap_distribution.py`).

## Environment Variables

Copy the committed `.env.example` templates before running locally (never commit `.env` or `frontend/.env`):

Root `.env` (loaded explicitly from repo root by `backend/config/settings.py`):
- `DJANGO_SECRET_KEY` — Required when `DEBUG=False`.
- `DEBUG` — Set `True` for local development (`False` default).
- `ALLOWED_HOSTS` — Comma-separated allowed hostnames (e.g., `localhost,127.0.0.1`).
- `CORS_ALLOWED_ORIGINS` — Comma-separated frontend origins (e.g., `http://localhost:5173`).
- `MAPBOX_TOKEN` — Server-side Mapbox token used for `/api/geocode` and `/api/analyze` routing.
- `NUM_PROXIES` — Number of reverse proxies in front of Django (`0` default) for `X-Forwarded-For` throttle IP resolution.
- `THROTTLE_RATE_GEOCODE`, `THROTTLE_RATE_ANALYZE`, `THROTTLE_RATE_HEATMAP` — Optional overrides (defaults: `120/min`, `20/min`, `20/min`).

Frontend `frontend/.env`:
- `VITE_API_BASE_URL` — Backend URL (e.g., `http://localhost:8000`).
- `VITE_MAPBOX_TOKEN` — Client Mapbox public token (`pk.*`) for Mapbox GL basemap tiles.

## Setup & Running Locally

### Backend
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py runserver 8000
```
In production, run with `gunicorn -c gunicorn.conf.py config.wsgi:application` (`workers = 1`, `threads = 4`) so in-process `LocMemCache` entries for cached route sets, weather tiles, and rate-limit counters are shared across requests.

### Frontend
```powershell
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` (or `http://localhost:5173/?demo=1` in dev mode for synthetic multi-risk fixture data).

## API Endpoints

- `GET /api/health` (and `/api/health/`) — Readiness probe returning `{"status": "ok"}`.
- `GET /api/geocode?q=...&proximity=lat,lng` — US forward-geocoding autocomplete (minimum 3 characters, Mapbox Geocoding API, cached).
- `POST /api/analyze` — Validates `origin`, `destination`, offset-aware ISO-8601 `departure`, `load_lb` (`1..150000`), and `interval` (`10|25|50|"auto"`). Returns up to 3 routes sorted fastest-first with simplified geometries, ETA-based checkpoints, half-gap `weight_miles`, per-route summary stats, `recommended_route_id`, `recommendation_reason`, `route_set_id`, `effective_departure`, `weather_available`, and `warnings`.
- `GET|POST /api/heatmap` — Generates 49 hourly risk frames (`0..48` hours from departure floored to the hour) across a sampled corridor grid (`<= 200` points). Falls back to `origin`/`destination` if `route_set_id` expired.

## Assumptions & Notes

- **Wind metric (`wind_speed_10m`)**: Open-Meteo is queried for `wind_speed_10m` (mph), not `wind_gusts_10m`, matching sustained wind threshold assumptions.
- **Precipitation timing**: Open-Meteo `rain`, `showers`, and `snowfall` represent totals over the preceding hour; ETA lookups select the hourly bucket covering the ETA (or next hour at/after ETA), whereas `wind_speed_10m` is linearly interpolated between bracketing hours. On-the-hour heatmap frames match both rules consistently.
- **Ranking order**: Routes are compared by `(round(no_travel_miles, 1), round(severe_miles, 1), round(high_miles, 1), round(avg_risk, 2), duration_seconds)`. Adding `no_travel_miles` first ensures impassable conditions always outrank severe/high exposure.
- **In-process caching & throttling**: `LocMemCache` stores route sets, Open-Meteo `(lat, lng, hour)` buckets, and DRF per-IP throttle counters inside a single process; deploy with `--workers 1` (`gunicorn.conf.py`) or replace `CACHES` with Redis before scaling workers horizontally.
- **Edge cases**: Identical origin/destination (`< 0.25 mi`) returns HTTP `400`; short trips (`< 10 mi`) sample endpoints without error; long trips (`> 1500 mi`) keep 50 mi auto spacing and flag checkpoints past the 16-day forecast horizon with a warning; if Mapbox returns only 1–2 distinct routes after perpendicular via-waypoint fallbacks, partial routes plus warnings are returned; if all routes encounter `No Travel`, the UI surfaces a delay-departure warning; upstream weather outages degrade gracefully (`weather_available: false`) without dropping routes.

## Checks

```powershell
# Backend tests & lint
cd backend
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -q

# Frontend tests, lint, formatting, typecheck & build
cd frontend
npm test
npm run lint
npm run format:check
npm run build
```
