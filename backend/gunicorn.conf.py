"""Gunicorn configuration for Weather-Aware Truck Routing backend."""

import os

# Use a single worker process with multiple threads (--workers 1 --threads 4)
# because route-set and Open-Meteo weather caches use Django's in-process
# LocMemCache; multiple worker processes would not share cached route sets,
# weather frames, or rate-limit protections.
workers = 1
threads = 4
worker_class = "gthread"
bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
timeout = 60
