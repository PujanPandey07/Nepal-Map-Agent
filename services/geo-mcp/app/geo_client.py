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
    """geo-data could not answer: it is down, too slow, or rejected the request.

    status_code is geo-data's HTTP status (e.g. 404, 422) when it did answer,
    or None when it could not be reached at all.
    """

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


async def _request(
    method: str,
    path: str,
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
) -> dict:
    """
    Send one request to geo-data (GET with params, or POST with a JSON body)
    and return the JSON answer.  Every error becomes a GeoDataError.
    """
    # Leave out values that were not given (None), so geo-data uses its defaults.
    if params:
        params = {key: value for key,
                  value in params.items() if value is not None}
    if json_body:
        json_body = {key: value for key,
                     value in json_body.items() if value is not None}

    try:
        async with httpx.AsyncClient(
            base_url=config.GEO_DATA_URL,
            timeout=config.GEO_DATA_TIMEOUT_S,
        ) as client:
            response = await client.request(method, path, params=params, json=json_body)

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
            f"geo-data returned HTTP {response.status_code}: {detail}", response.status_code)

    return response.json()


# ── One function per geo-data endpoint ───────────────────────────────────────

async def search_routes(query: Optional[str] = None, limit: int = 10) -> dict:
    """GET /routes: trek routes, longest first; query matches name, English name or ref."""
    return await _request("GET", "/routes", params={"q": query, "limit": limit})


async def get_route(relation_id: int, detail: str = "low") -> dict:
    """GET /routes/{relation_id}: one route (with its geometry)."""
    return await _request("GET", f"/routes/{relation_id}", params={"detail": detail})


async def resolve_place(query: str) -> dict:
    """GET /resolve: place name -> best match, or options if ambiguous."""
    return await _request("GET", "/resolve", params={"q": query})


async def get_profile(lat: float, lon: float) -> dict:
    """GET /profile: province, district, local level, ward and census data for a point."""
    return await _request("GET", "/profile", params={"lat": lat, "lon": lon})


async def get_amenities(lat: float, lon: float, radius_m: int) -> dict:
    """GET /amenities: disaster-relevant amenities within radius_m of a point."""
    return await _request("GET", "/amenities", params={"lat": lat, "lon": lon, "radius_m": radius_m})


async def get_area_amenities(
    local_level_code: str,
    top_n: int = 10,
    near_lat: Optional[float] = None,
    near_lon: Optional[float] = None,
) -> dict:
    """POST /amenities/area: amenities inside one local level (municipality)."""
    return await _request(
        "POST",
        "/amenities/area",
        json_body={
            "local_level_code": local_level_code,
            "top_n": top_n,
            "near_lat": near_lat,
            "near_lon": near_lon,
        },
    )
