# Weather-Aware Truck Routing — Complete Architecture, Stack, Build & Troubleshooting Guide

A full-stack web application that helps truck drivers and dispatchers compare up to three US driving routes by departure-to-arrival weather hazards, truck load weight wind-escalation rules, travel time, and a 0–48 hour corridor weather-risk heatmap.

---

## 1. Tech Stack

### Backend (`backend/`)
| Layer | Technology / Package | Version | Purpose |
| :--- | :--- | :--- | :--- |
| Language | Python | `3.13.13` | Pinned in `backend/.python-version` and `render.yaml` |
| Web Framework | Django | `6.1.4` | Request routing, middleware (`GZipMiddleware`, security, timezone support), `LocMemCache` |
| API Layer | Django REST Framework | `3.18.3` | Endpoints, custom exception JSON formatting, proxy-aware per-IP rate throttling |
| CORS & Static | `django-cors-headers`, `whitenoise` | `4.9.0`, `6.12.0` | Cross-origin frontend access and static file serving (`collectstatic`) |
| HTTP Client | `requests` + `urllib3.Retry` | `2.34.2` | Connection pooling and bounded retries to Mapbox and Open-Meteo |
| App Server | `gunicorn` (`gthread`) | `27.0.1` | `workers = 1`, `threads = 8`, `timeout = 60` (`backend/gunicorn.conf.py`) |
| Environment | `python-dotenv` | `1.2.4` | Explicit loading of root `.env` when present |
| Testing & Lint | `pytest`, `pytest-django`, `ruff` | `9.2.0`, `4.14.0`, `0.17.6` | Unit, integration, throttle, and settings tests; static lint (`backend/ruff.toml`) |

### Frontend (`frontend/`)
| Layer | Technology / Package | Version | Purpose |
| :--- | :--- | :--- | :--- |
| UI Library | React + React DOM | `19.3.1` | Component UI, `React.lazy` + `Suspense` code splitting, `memo` isolation |
| Language & Build | TypeScript + Vite | `6.0.3` + `8.4.0` | Strict type-checking (`tsc`), production bundling (`vite build`) |
| Styling | Tailwind CSS + `@tailwindcss/vite` | `4.3.5` | Responsive dark UI (`375 px` mobile to desktop) |
| Data Fetching | `@tanstack/react-query` | `5.108.7` | Analyze mutation state, loading/error states, cancellation |
| Mapping | `mapbox-gl` + `react-map-gl` | `3.36.1` + `8.1.3` | WebGL route lines, risk-colored checkpoint layers, popups, heatmap circle layer |
| Timezones | `tz-lookup` | `6.1.25` | Coordinate-to-IANA timezone lookup for checkpoint local ETAs |
| Testing & Lint | `vitest`, `eslint`, `typescript-eslint`, `prettier` | `5.1.2`, `10.16.0`, `8.75.0`, `3.10.2` | Pure helper & client unit tests, hooks/TS linting, formatting (`npm run lint`, `npm run format:check`) |

### External APIs & Hosting
- **Geocoding & Routing**: Mapbox Geocoding v5 (`mapbox.places`, US-focused autocomplete) and Mapbox Directions v5 (`driving`, `geometries=geojson`, `overview=full`, `annotations=duration,distance`).
- **Weather Forecasts**: Open-Meteo Forecast API (`/v1/forecast`, keyless free tier, `wind_speed_10m`, `rain`, `showers`, `snowfall`).
- **Deployment**: **Render** (`backend/`, free web service via `render.yaml`) + **Vercel** (`frontend/`, Vite static SPA).

---

## 2. System Architecture & Request Flow

```mermaid
flowchart LR
    U["Driver / Browser (React + Mapbox GL JS)"] -->|"GET /api/health (3s cold-start detector)"| API["Django + DRF API (Gunicorn: 1 worker, 8 threads)"]
    U -->|"GET /api/geocode?q=..."| API
    U -->|"POST /api/analyze (90s timeout, 1 retry)"| API
    U -->|"POST /api/heatmap (background)"| API

    API -->|"Geocoding + Directions"| MB["Mapbox APIs"]
    API -->|"Sequential 50-coord batches"| OM["Open-Meteo API"]
    API -->|"route_set, weather tiles, throttle counters"| CACHE["Django LocMemCache (in-process)"]

    U -.->|"Fallback ONLY when backend weather_available=false (e.g. Render IP 429)"| OM
```

### API Endpoints (`backend/trips/urls.py`)
All routes accept both no-slash and trailing-slash URLs:
- **`GET /api/health`**: Lightweight health probe returning `{"status": "ok"}` with zero external API calls and no throttling.
- **`GET /api/geocode?q=<query>&proximity=<lat,lng>`**: US forward-geocoding autocomplete (`>= 3` characters, cached 1 hour, throttled at `120/min` per IP).
- **`POST /api/analyze`**: Validates `origin`, `destination`, offset-aware ISO-8601 `departure` (1-hour past grace, up to 15 days ahead), integer `load_lb` (`1..150,000`), and `interval` (`10 | 25 | 50 | "auto"`). Returns up to 3 routes, simplified display geometries (`simplify_rdp`), ETA checkpoints with `weight_miles`, route summary stats, recommendation reason, `route_set_id`, `effective_departure`, `weather_available`, and `warnings` (`20/min` per IP).
- **`GET|POST /api/heatmap`**: Generates 49 hourly corridor risk frames (`Hour 0..48` from floored departure UTC hour) across `<= 200` grid points. Reuses cached route sets by `route_set_id` or falls back to resolving `origin`/`destination` (`20/min` per IP).

---

## 3. Core Algorithms & Domain Logic

### A. 3-Route Generation & Overlap Deduplication (`backend/trips/services/routing.py`, `geometry.py`)
1. Rejects nearly identical endpoints (`haversine(origin, destination) < 0.25 mi` → HTTP `400`, `same_origin_destination`).
2. Calls Mapbox Directions with `alternatives=true` first.
3. Filters out routes slower than `1.5×` the fastest route duration and deduplicates routes whose sampled geometry overlaps `> 90%` (`geometry_overlap_ratio` samples every ~`5 mi` up to `300` points with `1.0 mi` haversine tolerance), always keeping the faster route.
4. If `< 3` distinct routes exist, dispatches parallel `alternatives=false` via-waypoint requests using perpendicular offsets anchored at the primary route's midpoint across bounded distance tiers (left and right of origin → destination bearing). Returns up to 3 routes sorted fastest-first (`route-1`..`route-3`) plus warnings if fewer than 3 exist.
5. Aligns segment annotations (`duration`, `distance`) with coordinate counts; proportionally distributes total duration by segment distance if Mapbox annotations omit segments.
6. Keeps full-resolution polylines server-side for distance/ETA accuracy while returning Ramer-Douglas-Peucker simplified geometries (`simplify_rdp`, `0.1 mi` tolerance, `<= 1500` vertices) to keep JSON payloads small.

### B. ETA-Based Checkpoint Sampling (`backend/trips/services/sampling.py`)
- Sampling interval (`resolve_interval`): explicit `10`, `25`, or `50` miles, or `auto` (`<= 100 mi → 10 mi`, `<= 500 mi → 25 mi`, `> 500 mi → 50 mi`).
- Always includes origin (`mile 0`) and destination.
- Checkpoint ETAs are computed by `bisect_right` lookup against cumulative distances and linear interpolation within the enclosing segment's `segment_durations`, added to normalized UTC `departure`.

### C. Weather Classification & Load Escalation Rules (`backend/trips/services/risk.py`)
Risk levels: `LOW = 0`, `MODERATE = 1`, `HIGH = 2`, `SEVERE = 3`, `NO_TRAVEL = 4`.

| Condition | Low (`0`) | Moderate (`1`) | High (`2`) | Severe (`3`) | No Travel (`4`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Wind (`wind_speed_10m`, mph)** | `< 25` | `25 – < 35` | `35 – < 45` | `45 – < 55` | `>= 55` |
| **Rain (`rain + showers`, in/hr)** | `< 0.10` | `0.10 – < 0.25` | `0.25 – < 0.50` | `0.50 – 1.00` | `> 1.00` |
| **Snow (`snowfall`, in/hr)** | `< 0.5` | `0.5 – < 1.0` | `1.0 – < 2.0` | `2.0 – 3.0` | `> 3.0` |

**Load Weight Escalation Rules** (applied to wind):
- Wind `>= 55 mph` → `No Travel` for any load.
- Wind `45 – 54.9 mph` and `load_lb > 30,000` → escalated to `No Travel`.
- Wind `35 – 44.9 mph` and `load_lb > 40,000` → escalated to `Severe`.
- Checkpoint overall level = `max(load_adjusted_wind, rain, snow)`.

**Temporal Weather Lookup (`backend/trips/services/weather.py`)**:
- Open-Meteo `wind_speed_10m` is instantaneous at the hourly timestamp → linearly interpolated between bracketing UTC hours `floor_h` and `ceil_h`.
- Open-Meteo `rain`, `showers`, and `snowfall` represent totals over the preceding hour → selects the hourly bucket at `ceil_h` (covering the ETA) rather than linearly interpolating precipitation totals.
- Checkpoints past the 16-day forecast limit clamp to the final available hour and trigger a beyond-horizon warning.

### D. Mile-Weighted Ranking (`backend/trips/services/recommend.py`)
- Each checkpoint owns half the mile gap to its neighbors (`compute_checkpoint_weights`); weights sum strictly to the route's total distance and are returned to the frontend as `weight_miles` so sidebar bars match ranking math identically.
- Routes are compared by rounding mileage buckets to `0.1 mi` and average risk to `2` decimals:
  ```python
  (
      round(no_travel_miles, 1),
      round(severe_miles, 1),
      round(high_miles, 1),
      round(avg_risk, 2),
      duration_seconds,
  )
  ```
- Adding `no_travel_miles` first guarantees impassable routes never beat passable alternatives. If all routes contain `No Travel` miles, the recommendation and UI banner advise delaying departure.

### E. 49-Hour Corridor Heatmap (`backend/trips/services/heatmap.py` & `frontend/src/components/HeatmapOverlay.tsx`)
- `build_corridor_grid` samples every `~25 mi` along all 3 routes, adds `±15 mi` lateral offsets, deduplicates points closer than `~8 mi`, and adapts spacing if needed to stay `<= 200` points.
- Backend computes 49 hourly frames (`Hour 0..48` aligned to departure floored to the UTC hour) with optional per-condition `condition_frames` (`wind`, `rain`, `snow`) stripped automatically if gzipped JSON exceeds `150 KB`.
- Frontend builds one stable GeoJSON `FeatureCollection` once and scrubs frames in-place via `requestAnimationFrame` + `map.getSource(...).setData(...)`, using refs for DOM text updates so `RouteMap`, `RouteCard`, and `TripForm` experience **0 React re-renders** during playback or slider dragging.

---

## 4. Repository Structure & Scripts

```text
Weather_Aware_Truck_Routing/
├── .env.example                 # Root backend env template (placeholders only)
├── ARCHITECTURE.md              # This full technical architecture & troubleshooting doc
├── DEPLOY.md                    # Render + Vercel step-by-step deploy & NUM_PROXIES test guide
├── README.md                    # Quick setup, assumptions, API summary, and local check commands
├── render.yaml                  # Render Blueprint (Python 3.13.13, collectstatic, gunicorn)
├── docs/
│   └── SPEC.md                  # Product specification & evaluation rules
├── scripts/
│   ├── live_check_routes.py     # Diagnostic script verifying live Mapbox 3-route generation
│   └── check_heatmap_distribution.py # Live heatmap payload size, risk counts, and 20k vs 45k lb check
├── backend/
│   ├── .python-version          # Pins 3.13.13 for Render
│   ├── gunicorn.conf.py         # workers=1, threads=8, timeout=60 (shared LocMemCache)
│   ├── pytest.ini               # DJANGO_SETTINGS_MODULE=config.settings
│   ├── requirements.txt         # Pinned Python 3.13.13 dependencies
│   ├── ruff.toml                # Ruff lint config (E, F, I, UP, B, W)
│   ├── config/
│   │   ├── settings.py          # Production guards, CORS, DRF throttling, cache & heatmap settings
│   │   └── urls.py              # Mounts /admin/ and /api/
│   └── trips/
│       ├── exceptions.py        # Structured {"error": {"code", "message"}} for ServiceError & 429
│       ├── throttles.py         # Proxy-aware per-IP rate throttles (geocode/analyze/heatmap)
│       ├── views.py             # health, geocode, analyze, heatmap DRF views
│       ├── services/
│       │   ├── errors.py        # Domain error hierarchy (InvalidInput, NotFound, UpstreamAPI, Config)
│       │   ├── http.py          # Shared retry Session (respect_retry_after_header=False, cookie-free)
│       │   ├── geocoding.py     # Mapbox forward geocoding + validated Place dataclass
│       │   ├── geometry.py      # Haversine, bisect interpolation, resampling, offsets, RDP, overlap
│       │   ├── routing.py       # 3-route Mapbox Directions + via-waypoint fallback
│       │   ├── risk.py          # Pure weather thresholds + load escalation engine
│       │   ├── weather.py       # Sequential 50-coord Open-Meteo batch client + 30 min cache
│       │   ├── sampling.py      # Interval resolution + cumulative duration ETA computation
│       │   ├── recommend.py     # Half-gap mile weights, labels, ranking tuple & reasons
│       │   ├── analyze.py       # /api/analyze orchestrator + resilient weather-unavailable fallback
│       │   └── heatmap.py       # Corridor grid + 49-hour frame generator
│       └── tests/               # 144 pytest tests across 12 test modules
└── frontend/
    ├── .env.example             # VITE_API_BASE_URL and VITE_MAPBOX_TOKEN template
    ├── eslint.config.js         # ESLint 10 + react-hooks + typescript-eslint
    ├── .prettierrc              # Formatting configuration
    ├── package.json             # Scripts: dev, build, test, lint, format:check
    └── src/
        ├── App.tsx              # Cold-start wake detector, lazy-loaded map/heatmap, fallback trigger
        ├── index.css            # Tailwind v4 + .mapboxgl-popup { z-index: 40 }
        ├── api/
        │   ├── client.ts        # Typed API client, 90s timeout, 1 network retry, 429 parsing
        │   └── client.test.ts   # Vitest suite for timeout & network retry logic
        ├── components/
        │   ├── TripForm.tsx     # Origin/dest inputs, local datetime bounds, 1–150k lb validation
        │   ├── PlaceAutocomplete.tsx # 300ms debounced US geocoding with AbortController
        │   ├── RouteCard.tsx    # Route stats, risk-by-mile bar, checkpoint list, keyboard nav
        │   ├── RouteMap.tsx     # Lazy Mapbox GL JS map, GeoJSON layers, dynamic top/bottom popups
        │   └── HeatmapOverlay.tsx # Risk-scaled blurred circles, rAF slider, mobile/desktop collapse
        ├── dev/
        │   └── demoAnalysis.ts  # DEV-only ?demo=1 multi-risk synthetic fixture (excluded from dist)
        └── utils/
            ├── datetime.ts      # Offset-aware ISO-8601 conversion & 15-day departure bounds
            ├── datetime.test.ts # process.env.TZ tests (Asia/Kolkata, America/Chicago DST)
            ├── heatmap.ts       # Frame GeoJSON builders, "Hour N of 48", horizon clamping helpers
            ├── heatmap.test.ts  # Unit tests for frame conversion & 15-day forecast limits
            ├── risk.ts          # Color/label mappings & Route 1/2/3 display names
            ├── timezone.ts      # Coordinate-local ETA formatting via tz-lookup
            ├── weatherFallback.ts # Browser Open-Meteo fallback + spec risk/ranking hydration
            └── weatherFallback.test.ts # Tests for thresholds, interpolation, and 429 retry hydration
```

---

## 5. Build History From Scratch to Production

1. **Django Scaffold & Risk Engine (`8762d63`)**: Initialized `/backend`, `/api/health`, `requirements.txt`, `.gitignore`, and the framework-free `risk.py` classification/load rules with boundary unit tests.
2. **Geocoding, Geometry & 3-Route Generation (`60ee30e`)**: Added `Place` validation, Mapbox `/api/geocode`, `geometry.py` geodesic helpers, and 3-route generation with parallel perpendicular via-waypoint fallbacks and `90%` overlap deduplication.
3. **Weather Client, Sampling, Ranking & `/api/analyze` (`9e7b1f6`, `3dd6776`)**: Built batched Open-Meteo fetching, cumulative-duration ETA interpolation, RDP geometry simplification, mile-weighted ranking, timezone-safe UTC handling, and precipitation timing fixes.
4. **49-Hour Corridor Heatmap (`5728fa3`, `44e716e`)**: Added `build_corridor_grid`, `start_date`/`end_date` windowed fetches, GZip compression, `route_set_id` expiration fallback, `gunicorn.conf.py`, and distribution inspection scripts.
5. **Frontend Scaffold, Interactive Map & Heatmap (`bfa20f0`, `b82b141`, `25d57cf`, `084e380`)**: Scaffolded Vite + React + Tailwind app, implemented Mapbox GL GeoJSON line/circle layers, `tz-lookup` popups, DEV-only `?demo=1` fixture, blurred risk-scaled heatmap circles, and `requestAnimationFrame` slider scrubbing.
6. **Audit, Performance, Throttling & Accessibility (`f502e15`, `54f019d`, `22c2c6c`, `e9c94e9`)**: Rejected identical origin/destination (`< 0.25 mi`), added proxy-aware DRF rate throttling (`NUM_PROXIES`), `React.lazy` split Mapbox out of the initial entry bundle, added loading skeletons, keyboard navigation, No Travel delay banners, Ruff, ESLint, Prettier, and `README.md`.
7. **Mobile & Forecast Horizon Polish (`269447a`, `da4fb74`, `69c7c28`)**: Fixed `< 1024 px` map collapse, moved mobile heatmap controls to a bottom-docked collapsible bar, added auto-flipping downward popups (`anchor="top"`) for upper-half markers, `z-index: 40` stacking, `process.env.TZ` tests, and 15-day horizon limiting.
8. **Deployment & Live Production Fixes (`c458a36`, `652cdec`, `8f05df2`, `d258122`, `fa689df`)**: Added `render.yaml`, `DEPLOY.md`, cold-start detection, 90s client timeouts/retries, fixed Render `ALLOWED_HOSTS`, fixed Open-Meteo `429 Retry-After` worker-thread blocking, serialized Open-Meteo batches, added browser weather fallback hydration, and moved/slimmed the desktop heatmap bar.

---

## 6. Problems Encountered & How They Were Solved

| Area | Problem Faced | Root Cause | Solution Implemented |
| :--- | :--- | :--- | :--- |
| **Timezones & Precipitation** | Mixed naive/aware datetimes and wrong rain/snow interpolation | Open-Meteo timestamps are UTC; `rain`/`showers`/`snowfall` are preceding-hour sums, not instantaneous values | Enforced `USE_TZ=True` and offset-required ISO-8601 inputs (`reject naive` with 400); kept linear interpolation for `wind_speed_10m` and selected the covering `ceil` hour for precipitation (`3dd6776`). |
| **Weather Cache Collision** | Running `/api/analyze` (`forecast_days=1`) cached `_last_hour` and caused `/api/heatmap` (`48h`) to skip fetching day 2 | `_last_hour_cache_key` cached day 0's final hour even for partial-window analyze calls | Restricted `_last_hour_cache_key` updates to true full-horizon responses (covering the 16-day forecast end) and added a regression test in `test_weather.py`. |
| **Mapbox Heatmap Visuals** | Mapbox's native `heatmap` layer summed overlapping weights, making a cluster of Moderate points look redder than an isolated Severe point; `'zoom'` nested inside `'case'` threw Mapbox style errors | Native heatmaps visualize spatial density × weight, and Mapbox v3 restricts `['zoom']` to top-level `'interpolate'`/`'step'` expressions | Replaced with a blurred `'circle'` layer (`filter: ['>', ['get', 'risk'], 0]`), top-level zoom `'interpolate'` multiplying by `'match'` risk factors (`0.72×..1.38×`), reduced blur for Severe/No Travel, and crisp `#fecaca` stroke rings on No Travel (`25d57cf`, `084e380`). |
| **Slider Smoothness & Bundle Size** | React re-renders during slider scrubbing caused frame drops, and eager Mapbox imports bloated initial load (`375.9 kB` entry JS + `72.3 kB` CSS) | Passing slider state through `App.tsx` re-rendered `RouteMap` and route cards | Isolated slider state inside `HeatmapOverlay` with direct `source.setData` + DOM refs inside `requestAnimationFrame` (`0` RouteMap renders, `0` network requests, `0.21 ms` avg `setData`), and `React.lazy` split Mapbox (`345.8 kB` entry JS, `34.8 kB` entry CSS) (`54f019d`). |
| **Mobile Map Collapse & Popup Clipping** | On `375×812`, `.mapboxgl-canvas` collapsed to `0 px` height; later, top-half checkpoint popups were clipped by the top heatmap bar | Parent `<main>` only set `min-h-*` (indefinite CSS height so `h-full` failed), and `anchor="bottom"` forced upper popups under `z-20` top overlays | Gave `<main>` explicit `h-[68vh] min-h-[500px]` + `absolute inset-0` map wrapper, docked collapsible heatmap controls at the bottom on `< sm`, collapsed mobile legend to a top-left chip, set `.mapboxgl-popup { z-index: 40 }`, and flipped upper-half popups to `anchor="top"` (`269447a`, `da4fb74`, `69c7c28`). |
| **Render Deployment `400`** | Render `/api/health` and `/api/geocode` returned HTML `Bad Request (400)` | Missing `weather-aware-truck-routing-l0s7.onrender.com` in `ALLOWED_HOSTS` (and initial `NUM_PROXIE` key typo missing `S`) | Fixed `ALLOWED_HOSTS` and `NUM_PROXIES` env vars in Render, verified `HTTP 200` on `/api/health` and JSON-only `406` on HTML `Accept` headers. |
| **Render 90s Timeout / Deadlock** | Even short trips timed out at 90s on Render while working in ~10s locally, eventually stalling `/api/health` too | Open-Meteo returned `429` with a long `Retry-After` to Render's shared outbound IP; `urllib3.Retry` (`respect_retry_after_header=True` default) slept inside `gthread` worker threads, exhausting all 4 threads | Set `respect_retry_after_header=False` in `http.py`, removed `429` from Open-Meteo's retry `status_forcelist`, added `(5s, 10s)` connect/read timeouts, disabled shared `Session` cookies across threads, and bumped Gunicorn `threads = 8` (`8f05df2`). |
| **Open-Meteo `429` in Production** | After unblocking workers, Render's shared NAT IP still hit Open-Meteo `429` (`weather_available: false`); initial browser fallback also hit `429` on parallel batches | Open-Meteo throttles shared cloud IPs and enforces a strict **~1 concurrent request per IP** cap | Serialized Open-Meteo chunk fetching (`backend/trips/services/weather.py` sequentially; `enqueueOpenMeteo` mutex in `weatherFallback.ts` with `200 ms` gap, 15-min cache, and `2` automatic `429` retries) so visitors hydrate live weather directly when Render's IP is throttled (`d258122`, `fa689df`). |
| **Desktop Heatmap Bar Blocking Map** | Top-left `max-w-2xl` bar hid Alaska and Pacific Northwest corridors | Large opaque box over the upper-left quadrant + insufficient `fitBounds` top padding | Moved desktop bar to `top-2.5 right-14` beside zoom controls, shrunk width/padding (`max-w-lg`, translucent `bg-slate-950/75`), added desktop **`Hide Bar ▴` / `Heatmap ▾`** collapse, and increased `fitBounds` desktop top padding to `145 px` (`d258122`). |

---

## 7. Verification Commands

Run locally from the repository root:

```powershell
# Backend lint, static collection, and test suite (144 tests)
cd backend
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe manage.py collectstatic --noinput
.\.venv\Scripts\python.exe -m pytest -q

# Frontend lint, formatting, unit tests (15 tests), typecheck, and build
cd frontend
npm run lint
npm run format:check
npm test
npm run build
```

For production Render/Vercel deployment instructions and `NUM_PROXIES` verification, see [DEPLOY.md](file:///c:/Users/ajayt/Weather_Aware_Truck_Routing/DEPLOY.md).
