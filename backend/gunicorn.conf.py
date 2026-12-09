"""Gunicorn configuration for Weather-Aware Truck Routing backend."""

import os

# Single worker process with 8 threads (--workers 1 --threads 8):
# route sets, Open-Meteo weather tiles, and DRF throttle counters use
# Django's in-process LocMemCache, so multiple worker processes would not share
# cached state or enforce consistent per-IP limits; 8 threads handle concurrent
# network I/O and keep /api/health responsive inside that shared cache.
workers = 1
threads = 8
worker_class = "gthread"
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
# 60 s gives enough headroom for parallel Mapbox via-waypoint fallback calls and
# chunked Open-Meteo heatmap fetches on cold cache without prematurely killing slow trips.
timeout = 60
