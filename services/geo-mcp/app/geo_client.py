# services/geo-mcp/app/geo_client.py
"""
The only place in geo-mcp that talks to the geo-data REST API.

Every function here:
  1. sends one HTTP request to geo-data,
  2. returns geo-data's JSON answer as a Python dict,
  3. or raises GeoDataError with a short, clear message if something went wrong.

The MCP tools in server.py call these functions; they never use httpx themselves.
"""
from typing import Any, Optional

import httpx

from app import config


class GeoDataError(Exception):
    """geo-data could not answer: it is down, too slow, or rejected the request."""


async def _get(path: str, params: dict[str, Any]) -> dict:
    """
    Send GET <GEO_DATA_URL><path>?<params> and return the JSON body.
    Every error is turned into a GeoDataError with a readable message.
    """
    # Leave out parameters that were not given (None), so geo-data uses its defaults.
    params = {key: value for key, value in params.items() if value is not None}

    try:
        async with httpx.AsyncClient(
            base_url=config.GEO_DATA_URL,
            timeout=config.GEO_DATA_TIMEOUT_S,
        ) as client:
            response = await client.get(path, params=params)

    except httpx.TimeoutException as exc:
        raise GeoDataError(
            f"geo-data did not answer within {config.GEO_DATA_TIMEOUT_S:g} seconds"
        ) from exc
    except httpx.RequestError as exc:
        # Connection refused, wrong address, DNS failure...
        raise GeoDataError(
            f"Could not reach geo-data at {config.GEO_DATA_URL} ({type(exc).__name__})"
        ) from exc

    if response.status_code >= 400:
        # geo-data explains errors in a "detail" field (FastAPI's standard format).
        # For invalid parameters (HTTP 422) "detail" is a list of problems; keep
        # only their readable "msg" parts.
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:200]
        if isinstance(detail, list):
            detail = "; ".join(str(item.get("msg", item))
                               for item in detail if isinstance(item, dict)) or str(detail)
        raise GeoDataError(
            f"geo-data returned HTTP {response.status_code}: {detail}")

    return response.json()


async def search_routes(query: Optional[str] = None, limit: int = 10) -> dict:
    """
    GET /routes: hiking / trek routes, longest first.
    query matches the route's name, English name or ref (e.g. "annapurna", "AC").
    """
    return await _get("/routes", {"q": query, "limit": limit})
