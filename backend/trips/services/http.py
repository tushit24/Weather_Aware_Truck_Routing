"""Shared HTTP session builder with bounded retries and non-blocking 429 handling."""

from collections.abc import Collection
from http.cookiejar import DefaultCookiePolicy

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def create_retry_session(
    total_retries: int = 2,
    backoff_factor: float = 0.3,
    status_forcelist: Collection[int] = (429, 500, 502, 503, 504),
    *,
    respect_retry_after_header: bool = False,
) -> requests.Session:
    """Create a requests.Session configured for bounded, thread-safe GET retries.

    ``respect_retry_after_header`` defaults to ``False`` so upstream ``Retry-After``
    headers (e.g., long cooldowns on shared cloud IPs) never park Gunicorn worker
    threads in ``time.sleep``.
    """
    retry = Retry(
        total=total_retries,
        connect=total_retries,
        read=total_retries,
        status=total_retries,
        backoff_factor=backoff_factor,
        status_forcelist=tuple(status_forcelist),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=respect_retry_after_header,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
