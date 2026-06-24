"""Server-side proxy to hr-api.

The browser only ever talks to hr-dashboard (same origin, signed-cookie session).
This module forwards requests to hr-api server-side, attaching HR_ADMIN_TOKEN as a
Bearer credential — the browser never holds an hr-api credential.
"""
import os

import httpx

HR_API_URL = os.environ.get("HR_API_URL", "http://hr-api:8001").rstrip("/")
HR_ADMIN_TOKEN = os.environ.get("HR_ADMIN_TOKEN", "")

# Shared async client (created at app startup, closed at shutdown). One pool for all
# proxied calls. The admin token rides on every request to hr-api.
_client: httpx.AsyncClient | None = None


def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=HR_API_URL,
            headers={"Authorization": f"Bearer {HR_ADMIN_TOKEN}"},
            timeout=15.0,
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def call_hr_api(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json: dict | None = None,
) -> httpx.Response:
    """Forward one call to hr-api. Returns the raw httpx.Response so callers can
    relay status code + JSON body faithfully."""
    client = get_client()
    return await client.request(method, path, params=params, json=json)
