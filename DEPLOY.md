# Deployment Guide (Render + Vercel)

This project deploys cleanly as two services:
- **Backend (`backend/`)**: Django + DRF + Gunicorn + WhiteNoise on **Render** (`render.yaml`).
- **Frontend (`frontend/`)**: Vite + React + TypeScript static SPA on **Vercel**.

---

## 1. Environment Variables Reference

### Backend (Render Web Service)

| Variable | Where Set | Required | Notes |
| :--- | :--- | :--- | :--- |
| `PYTHON_VERSION` | Render env / `render.yaml` | Yes | Pinned to `3.13.13` (also in `backend/.python-version`). |
| `DJANGO_SECRET_KEY` | Render env | Yes | Required when `DEBUG=False` (startup fails loudly if unset). Generate via:<br>`python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DEBUG` | Render env | Yes | Set to `False` in production (enables `SECURE_PROXY_SSL_HEADER` and JSON-only DRF renderers). |
| `ALLOWED_HOSTS` | Render env | Yes | Comma-separated hostnames, e.g. `weather-aware-truck-routing-api.onrender.com` (or `.onrender.com`). |
| `CORS_ALLOWED_ORIGINS` | Render env | Yes | Exact Vercel origin URL(s), e.g. `https://your-app.vercel.app` (no trailing slash). |
| `MAPBOX_TOKEN` | Render env | Yes | Public or server Mapbox token (`pk.*`) used server-side for `/api/geocode` and `/api/analyze`. Must **not** have browser URL restrictions. |
| `NUM_PROXIES` | Render env | Yes | Verified reverse-proxy hop count for `X-Forwarded-For` throttling (start with `0`, then verify on Render per Section 3). |
| `THROTTLE_RATE_GEOCODE` | Render env | No | Default `120/min`. |
| `THROTTLE_RATE_ANALYZE` | Render env | No | Default `20/min`. |
| `THROTTLE_RATE_HEATMAP` | Render env | No | Default `20/min`. |

### Frontend (Vercel Project)

> Note: Vite bakes `VITE_*` environment variables into the static JS bundle at **build time**. Whenever you change either variable on Vercel, trigger a fresh production deployment.

| Variable | Where Set | Required | Notes |
| :--- | :--- | :--- | :--- |
| `VITE_API_BASE_URL` | Vercel env | Yes | Public Render backend URL, e.g. `https://weather-aware-truck-routing-api.onrender.com` (no trailing slash). |
| `VITE_MAPBOX_TOKEN` | Vercel env | Yes | Public Mapbox token (`pk.*`). Can reuse your single default token (left unrestricted) or use a second URL-restricted token. |

---

## 2. Deployment Order of Operations

Follow this exact sequence so CORS and Mapbox token restrictions match live URLs cleanly:

### Step A — Deploy Backend on Render
1. In Render, create a **Web Service** (or **Blueprint** from root [`render.yaml`](./render.yaml)):
   - **Root Directory**: `backend`
   - **Runtime**: Python (`3.13.13`, pinned via `backend/.python-version` and `PYTHON_VERSION`)
   - **Build Command**: `pip install -r requirements.txt && python manage.py collectstatic --noinput`
   - **Start Command**: `gunicorn config.wsgi -c gunicorn.conf.py` (runs `workers=1`, `threads=4`, `timeout=60` so in-process `LocMemCache` stays shared)
   - **Health Check Path**: `/api/health`
2. Set `DEBUG=False`, generate `DJANGO_SECRET_KEY`, set `ALLOWED_HOSTS`, `MAPBOX_TOKEN`, `NUM_PROXIES=0` (until verified in Step 4), and leave `CORS_ALLOWED_ORIGINS` blank or placeholder temporarily.
3. Deploy and verify `https://<your-backend>.onrender.com/api/health` returns HTTP `200` `{"status": "ok"}`.

### Step B — Deploy Frontend on Vercel
1. Import the GitHub repository in Vercel:
   - **Root Directory**: `frontend`
   - **Framework Preset**: `Vite`
   - **Build Command**: `npm run build`
   - **Output Directory**: `dist`
   *(No custom `vercel.json` is needed because this app uses a single SPA entry without subpath routing.)*
2. Add build-time env vars:
   - `VITE_API_BASE_URL=https://<your-backend>.onrender.com`
   - `VITE_MAPBOX_TOKEN=<your-public-mapbox-token>`
3. Deploy and copy your live Vercel URL (e.g. `https://weather-aware-truck-routing.vercel.app`).

### Step C — Lock Down CORS & Mapbox URL Restrictions, Then Redeploy Backend
1. In Render **Environment**, set `CORS_ALLOWED_ORIGINS=https://<your-app>.vercel.app` (comma-separated if adding a custom domain or preview URL).
2. **Mapbox URL restrictions**:
   - **If you have 2 separate Mapbox tokens**: keep `MAPBOX_TOKEN` (Render) unrestricted for server-to-server requests, and restrict `VITE_MAPBOX_TOKEN` (Vercel) in **Mapbox Account → Access Tokens** to `https://<your-app>.vercel.app/*` (plus `http://localhost:5173/*` if shared for local testing).
   - **If you are using the single free default Mapbox token** for both `MAPBOX_TOKEN` and `VITE_MAPBOX_TOKEN`: **leave URL restrictions empty/unrestricted**. Adding a browser URL restriction to that shared token will block server-to-server Geocoding/Directions requests from Render (since Python `requests` calls do not send a browser `Referer` header).
3. **Redeploy the Render backend** so updated `CORS_ALLOWED_ORIGINS` takes effect.

---

## 3. Verifying `NUM_PROXIES` by Testing (Do Not Guess)

Render routes requests through edge proxy layers that append `X-Forwarded-For` entries (for example `client_ip, proxy_1` or `client_ip, proxy_1, proxy_2`). DRF extracts the client IP as the `NUM_PROXIES`-th entry from the right (`addrs[-NUM_PROXIES]`). Guessing `1` vs `2` can either let attackers spoof `X-Forwarded-For` to bypass throttling (`NUM_PROXIES` too low/high) or collapse all users onto one proxy IP bucket.

Verify the exact hop count directly against the live Render service:
1. Temporarily set on Render:
   - `THROTTLE_RATE_GEOCODE=2/min`
   - `NUM_PROXIES=1`
   and redeploy.
2. From one external machine, send 3 rapid requests with **different spoofed leftmost `X-Forwarded-For` values**:
   ```bash
   curl -i -H "X-Forwarded-For: 198.51.100.1" "https://<your-backend>.onrender.com/api/geocode?q=Denver"
   curl -i -H "X-Forwarded-For: 198.51.100.2" "https://<your-backend>.onrender.com/api/geocode?q=Denver"
   curl -i -H "X-Forwarded-For: 198.51.100.3" "https://<your-backend>.onrender.com/api/geocode?q=Denver"
   ```
   - **If request #3 returns `429 Too Many Requests` (`rate_limit_exceeded`)**: test from a **second distinct public IP** (e.g., mobile cellular hotspot).
     - If the second IP immediately gets `429` as well, `addrs[-1]` is a shared Render edge proxy IP, not your real IP — bump `NUM_PROXIES=2`, redeploy, and repeat!
     - If the second IP gets `200 OK` while your first IP hit `429` even with changing spoofed `X-Forwarded-For` headers, `NUM_PROXIES=1` is verified for your proxy topology.
   - **If request #3 still returned `200`**: spoofed headers changed the bucket, meaning `NUM_PROXIES` is `0` or misconfigured — re-check `NUM_PROXIES` and repeat.
3. Once verified, **remove or restore** `THROTTLE_RATE_GEOCODE=120/min` (unset to use default) and redeploy.

---

## 4. Post-Deploy Smoke Test Checklist

- [ ] `GET https://<your-backend>.onrender.com/api/health` returns `200` `{"status": "ok"}` (instant, no external API calls).
- [ ] `GET https://<your-backend>.onrender.com/api/analyze` (or `GET /api/geocode?q=Denver` with `Accept: text/html`) returns raw JSON only (no DRF HTML browsable API page).
- [ ] Open `https://<your-app>.vercel.app`:
  - [ ] Browser DevTools Console shows **0 CORS errors**.
  - [ ] If the free Render instance was asleep (>3 s `/api/health` delay), `"Starting the backend, this can take up to a minute"` appears and disappears automatically once `/api/health` answers; clicking **Analyze Routes** while waking still works cleanly.
  - [ ] Typing `"Chicago"` and `"Denver"` populates US autocomplete suggestions cleanly.
  - [ ] Submitting `Chicago → Denver` (`45,000 lb`) draws 3 color-coded routes, risk-colored checkpoints, recommendation summary, and loads the `0–48h` heatmap slider.
  - [ ] Scrubbing the heatmap slider produces **0 network requests**.
  - [ ] Inspecting mobile layout (~`375 px` width) shows stacked controls, docked collapsible heatmap bar, unoccluded zoom controls, and unclipped checkpoint popups.
