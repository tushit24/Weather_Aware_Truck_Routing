"""Gunicorn configuration for Weather-Aware Truck Routing backend."""

import os

# Single worker process with 4 threads (--workers 1 --threads 4):
# route sets, Open-Meteo weather tiles, and DRF throttle counters use
# Django's in-process LocMemCache, so multiple worker processes would not share
# cached state or enforce consistent per-IP limits; threads handle concurrent I/O
# inside that single shared cache.
workers = 1
threads = 4
worker_class = "gthread"
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
# 60 s gives enough headroom for parallel Mapbox via-waypoint fallback calls and
# chunked Open-Meteo heatmap fetches on cold cache without prematurely killing slow trips.
timeout = 60
