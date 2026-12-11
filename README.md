# Weather-Aware Truck Routing

Compare up to three US truck driving corridors for departure-to-arrival weather hazards by combining **Mapbox** driving routes, **Open-Meteo** hourly weather forecasts interpolated by checkpoint ETA, load-weight wind escalation rules, mile-weighted recommendation ranking, and a smooth **0–48 hour** corridor weather-risk heatmap.

For deep implementation internals and commit-by-commit build history, see [ARCHITECTURE.md](./ARCHITECTURE.md). For Render + Vercel production setup, see [DEPLOY.md](./DEPLOY.md).

---

## System Architecture

```mermaid
flowchart LR
    U["Browser SPA (React 19 + Mapbox GL JS)"] -->|"GET /api/health (3s cold-start check)"| API["Django + DRF API (Gunicorn: 1 worker, 8 threads)"]
    U -->|"GET /api/geocode (debounced autocomplete)"| API
    U -->|"POST /api/analyze (90s timeout, 1 retry)"| API
    U -->|"POST /api/heatmap (49 hourly frames)"| API

    API -->|"Geocoding + Directions + annotations"| MB["Mapbox APIs"]
    API -->|"Sequential 50-coord batches"| OM["Open-Meteo Forecast API"]
    API -->|"route_set, weather tiles, DRF throttles"| CACHE["Django LocMemCache"]

    U -.->|"Fallback queue ONLY if backend weather_available=false"| OM
```

### Request & Rendering Flow
1. **Cold-start warm-up**: On page load, the frontend calls `/api/health`; if a sleeping Render container takes `> 3 s`, a dismissible status notice (`"Starting the backend, this can take up to a minute"`) appears without blocking form submission.
2. **Route generation & fallback**: `POST /api/analyze` resolves validated `Place` endpoints, requests Mapbox Directions (`alternatives=true`, `overview=full`, `annotations=duration,distance`), and dispatches parallel perpendicular-offset via-waypoint fallbacks if `< 3` distinct (`<= 90%` overlap, `<= 1.5×` duration) routes exist.
3. **ETA-based weather scoring**: Checkpoints sampled at `10`, `25`, `50` mi (or `Auto`) compute exact ETAs from Mapbox `segment_durations`, look up Open-Meteo `wind_speed_10m` (interpolated) and preceding-hour `rain + showers` / `snowfall`, apply load-weight wind escalations, and rank routes via `(no_travel_miles, severe_miles, high_miles, avg_risk, duration_seconds)`.
4. **0–48h Heatmap & Fallback**: `/api/heatmap` generates up to `200` corridor grid points across 49 hourly frames in a single gzipped payload. If Render's shared NAT IP hits Open-Meteo `HTTP 429`, `weatherFallback.ts` hydrates routes and heatmap frames directly from `api.open-meteo.com` using a serialized 1-at-a-time browser queue.
5. **Lazy UI & 60 FPS Scrubbing**: Mapbox GL JS is split via `React.lazy`, and heatmap scrubbing updates GeoJSON `source.setData(...)` + DOM labels via `requestAnimationFrame` refs with **0 React re-renders** of `RouteMap`, cards, or the form.

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | Python `3.13.13`, Django `6.1.4`, Django REST Framework `3.18.3`, Gunicorn `27.0.1` (`gthread`), WhiteNoise `6.12.0`, `django-cors-headers`, `requests` / `urllib3`, `python-dotenv` |
| **Frontend** | React `19.3.1`, TypeScript `6.0.3`, Vite `8.4.0`, Tailwind CSS `4.3.5`, `@tanstack/react-query` `5.108.7`, Mapbox GL JS `3.36.1`, `react-map-gl` `8.1.3`, `tz-lookup` `6.1.25` |
| **External APIs** | Mapbox Geocoding v5, Mapbox Directions v5, Open-Meteo Forecast API (`/v1/forecast`) |
| **Quality & Hosting** | `pytest` / `pytest-django`, `ruff`, `vitest`, `eslint` + `typescript-eslint`, `prettier`, Render (backend), Vercel (frontend) |

---

## Risk Thresholds, Load Rules & Ranking

### Per-Condition Thresholds (Half-Open Intervals)
| Condition | Low (`0`) | Moderate (`1`) | High (`2`) | Severe (`3`) | No Travel (`4`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Wind (`wind_speed_10m`, mph)** | `< 25` | `25 – < 35` | `35 – < 45` | `45 – < 55` | `>= 55` |
| **Rain (`rain + showers`, in/hr)** | `< 0.10` | `0.10 – < 0.25` | `0.25 – < 0.50` | `0.50 – 1.00` | `> 1.00` |
| **Snow (`snowfall`, in/hr)** | `< 0.5` | `0.5 – < 1.0` | `1.0 – < 2.0` | `2.0 – 3.0` | `> 3.0` |

- **Load Rules**: Wind `>= 55 mph` → `No Travel` for any load; `45–54.9 mph` + `load > 30,000 lb` → `No Travel`; `35–44.9 mph` + `load > 40,000 lb` → at least `Severe`. Overall checkpoint risk = `max(load_adjusted_wind, rain, snow)`.
- **Mile-Weighted Ranking**: Each checkpoint owns half the mile gap to its neighbors (`weight_miles`). Routes rank lowest-first by `(round(no_travel_miles, 1), round(severe_miles, 1), round(high_miles, 1), round(avg_risk, 2), duration_seconds)`.

---

## Repository Layout

- `backend/` — Django + DRF API (`trips` app), pure risk/geometry/sampling/recommendation/weather services, proxy-aware throttles, `gunicorn.conf.py`, `ruff.toml`, and `144` pytest tests.
- `frontend/` — Vite + React + TypeScript SPA, lazy-loaded Mapbox map/heatmap layers, browser Open-Meteo fallback (`weatherFallback.ts`), `eslint`/`prettier`, and `15` Vitest unit tests.
- `docs/SPEC.md` — Original product specification and threshold/ranking rules.
- `scripts/` — One-off live verification scripts:
  - `scripts/live_check_routes.py` — Calls live Mapbox Directions for `Chicago → Denver` and `Denver → Salt Lake City` and verifies segment annotation alignment.
  - `scripts/check_heatmap_distribution.py` — Exercises `/api/heatmap` (`Denver → Salt Lake City`), prints risk level distributions across hours `0..48`, compares `45,000 lb` vs `20,000 lb`, and measures raw vs gzipped sizes.
- `render.yaml`, `DEPLOY.md`, `ARCHITECTURE.md` — Deployment blueprint, step-by-step cloud setup, and full technical reference.

---

## Problems Faced & How They Were Solved

| Problem | Root Cause | Fix Implemented |
| :--- | :--- | :--- |
| **Timezone & Precipitation Mismatch** | Naive `datetime-local` inputs vs UTC comparisons, plus linear interpolation wrongly averaging Open-Meteo's preceding-hour precipitation sums | Enforced offset-aware ISO-8601 departures (`USE_TZ=True`), interpolated `wind_speed_10m` linearly, and read preceding-hour `rain`/`showers`/`snowfall` from the `ceil` bucket covering the ETA (`3dd6776`). |
| **Analyze vs. Heatmap Weather Cache Bug** | Analyzing day 0 cached `_last_hour_cache_key`, causing `/api/heatmap` to skip fetching day 2 on overlapping points | Restricted `_last_hour_cache_key` writes strictly to full-horizon responses and added regression coverage in `test_weather.py` (`5728fa3`). |
| **Native Heatmap Weight Distortion & Zoom Error** | Mapbox native `heatmap` layers sum density × weight (making Moderate clusters look hotter than lone Severe points), and nesting `['zoom']` inside `'case'` fails Mapbox GL v3 validation | Switched to a blurred `'circle'` layer (`circle-blur`) scaled by top-level zoom `'interpolate'` × `'match'` risk factors (`0.72×..1.38×`), plus a pale pink-red stroke ring around dark `No Travel` points (`25d57cf`, `084e380`). |
| **Mapbox Canvas Collapse & Popup Clipping on Mobile (`375 px`)** | `<main>` used only `min-h-*` (indefinite flex height collapsed Mapbox's `h-full` canvas to `0 px`), and `anchor="bottom"` pushed top-half popups behind top overlays | Set explicit mobile height (`h-[68vh] min-h-[500px]`) + `absolute inset-0` wrapper, docked collapsible heatmap controls to the bottom on `< sm`, raised `.mapboxgl-popup` to `z-index: 40`, and auto-flipped upper-half popups to `anchor="top"` (`269447a`, `da4fb74`, `69c7c28`). |
| **Render `Bad Request (400)` & `NUM_PROXIES` Typo** | `ALLOWED_HOSTS` didn't match the `.onrender.com` host and a `NUM_PROXIE` env typo bypassed proxy hop extraction | Set exact Render host (`ALLOWED_HOSTS`), verified `NUM_PROXIES` via live `X-Forwarded-For` throttle testing (`DEPLOY.md`), and enabled JSON-only renderers in production (`c458a36`). |
| **Render 90s Timeouts & `/api/health` Worker Deadlock** | Open-Meteo returned `429` with a long `Retry-After` to Render's shared NAT IP; `urllib3.Retry` (`respect_retry_after_header=True` by default) slept inside `gthread` worker threads, starving all threads | Set `respect_retry_after_header=False` and disabled shared cookies in `http.py`, dropped `429` from Open-Meteo retries (`weather.py`) for instant graceful fallback, and raised `threads = 8` in `gunicorn.conf.py` (`8f05df2`). |
| **Persistent Open-Meteo `429` on Shared IPs & Burst Queues** | Render's shared IP hit Open-Meteo's free quota, and parallel chunk requests tripped Open-Meteo's `~1 concurrent request per IP` limit | Serialized Open-Meteo chunks on both backend and browser fallback (`enqueueOpenMeteo` single-request queue, `200 ms` spacing, 15-min client cache, `2` retries) so visitors receive full live weather + heatmap frames directly (`d258122`, `fa689df`). |
| **Desktop Heatmap Bar Obstructing Routes** | Wide `top-left` overlay covered Alaska and Pacific Northwest corridors | Repositioned desktop bar to `top-2.5 right-14`, reduced size/opacity (`max-w-lg`, `bg-slate-950/75`), added desktop **`Hide Bar ▴` / `Heatmap ▾`** collapse, and increased `fitBounds` top padding (`145 px`) (`d258122`). |

---

## Environment Variables & Local Setup

Copy the committed `.env.example` templates before running locally (`.env` and `frontend/.env` are gitignored):

- **Root `.env`** (see `.env.example`): `DJANGO_SECRET_KEY`, `DEBUG` (`True` locally, `False` in prod), `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `MAPBOX_TOKEN`, `NUM_PROXIES` (`0` locally), and optional `THROTTLE_RATE_GEOCODE` (`120/min`), `THROTTLE_RATE_ANALYZE` (`20/min`), `THROTTLE_RATE_HEATMAP` (`20/min`).
- **`frontend/.env`** (see `frontend/.env.example`): `VITE_API_BASE_URL` (`http://localhost:8000`) and `VITE_MAPBOX_TOKEN` (`pk.*`).

### Backend
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py runserver 8000
```
In production, Gunicorn runs with `gunicorn config.wsgi -c gunicorn.conf.py` (`workers = 1`, `threads = 8`, `timeout = 60`) so in-process `LocMemCache` entries for cached route sets, weather tiles, and rate-limit counters stay shared.

### Frontend
```powershell
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` (or `http://localhost:5173/?demo=1` in development mode for multi-risk synthetic corridor & heatmap data).

---

## API Endpoints & Assumptions

- `GET /api/health` (`/api/health/`) — Readiness probe returning `{"status": "ok"}`.
- `GET /api/geocode?q=...&proximity=lat,lng` — US forward-geocoding autocomplete (`>= 3` chars, cached).
- `POST /api/analyze` — Validates endpoints, offset-aware ISO-8601 `departure`, `load_lb` (`1..150000`), and `interval` (`10|25|50|"auto"`). Returns up to 3 routes, RDP-simplified geometries, ETA checkpoints with `weight_miles`, stats, recommendation, `route_set_id`, `effective_departure`, `weather_available`, and `warnings`.
- `GET|POST /api/heatmap` — Returns 49 hourly risk frames (`0..48h`) across `<= 200` corridor points; falls back to `origin`/`destination` if `route_set_id` expires.

**Key Assumptions & Edge Cases**:
- Uses sustained **`wind_speed_10m`** (not gusts) and treats precipitation as **preceding-hour totals** matching Open-Meteo semantics.
- Ranking prioritizes **`no_travel_miles` first** ahead of `severe_miles` because No Travel stretches are impassable.
- Identical origin/destination (`< 0.25 mi`) returns HTTP `400`; trips `< 10 mi` sample endpoints cleanly; trips `> 1500 mi` stay at `50 mi` auto spacing and warn beyond the 16-day forecast horizon; `< 3` available routes return partial options with warnings; all-`No Travel` results trigger a delay-departure alert banner.

---

## Checks

```powershell
# Backend lint, static collection, and tests (144 tests)
cd backend
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe manage.py collectstatic --noinput
.\.venv\Scripts\python.exe -m pytest -q

# Frontend lint, formatting, unit tests (15 tests), typecheck & build
cd frontend
npm run lint
npm run format:check
npm test
npm run build
```
