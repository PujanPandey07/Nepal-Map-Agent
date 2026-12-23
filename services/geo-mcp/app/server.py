# services/geo-mcp/app/server.py
"""
geo-mcp: an MCP server that offers geo-data's Nepal geography as tools.

Rules (see the project whiteboard):
  - Thin adapter: no database code here; every tool calls geo-data via geo_client.
  - Shaped for an LLM: tools return short summaries and ids, never long
    coordinate lists (a map frontend fetches geometry from geo-data directly).

Typical chain for a question like "hospitals near Chhatradev?":
  resolve_place -> find_amenities_nearby (or get_place_profile ->
  find_amenities_in_area for the whole municipality).

Run locally (from services/geo-mcp):
    .\\mcpenv\\Scripts\\python.exe -m app.server
Then connect an MCP client (e.g. MCP Inspector) to  http://127.0.0.1:8004/mcp
"""
import logging
import math
from typing import Annotated, Any, Awaitable, Optional

from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app import config, geo_client
from app.security import ApiKeyMiddleware, RateLimiter, parse_key_hashes

logging.basicConfig(
    level=config.LOG_LEVEL,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("geo-mcp")


# ── The server ────────────────────────────────────────────────────────────────
# Counts tools/call per client (see app/security.py).
rate_limiter = RateLimiter(per_minute=config.MCP_RATE_LIMIT_PER_MIN)

# "instructions" is sent to every client when it connects; AI apps usually show
# it to the model, so it explains how to use these tools well.
mcp = MCPServer(
    name="geo-mcp",
    version="0.3.0",
    instructions=(
        "Grounded geography for Nepal from OpenStreetMap and official boundaries, "
        "served by the nepal-map-agent geo-data service. Use these tools instead of "
        "guessing places, routes, distances or facilities. Start from a place name "
        "with resolve_place to get coordinates. Missing data means 'unknown', not "
        "'none': always pass on each result's data_warning to the user."
    ),
    middleware=[rate_limiter],
)

# Every tool only reads data.  Hints for clients (some ask the user before
# running tools that are not read-only).


def _read_only(title: str) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=True, open_world_hint=False)


# ── Small helpers ─────────────────────────────────────────────────────────────

async def _ask_geo_data(call: Awaitable[dict], tool: str) -> dict:
    """
    Wait for a geo_client call and turn its failures into ToolErrors, whose
    message the model gets to read.  (Any other exception counts as a crash:
    the SDK hides its text from the client.)
    """
    try:
        return await call
    except geo_client.GeoDataError as exc:
        logger.warning("%s failed: %s", tool, exc)
        if exc.status_code == 404:
            raise ToolError(f"Not found: {exc}") from exc
        if exc.status_code is not None and exc.status_code < 500:
            raise ToolError(f"Invalid request: {exc}") from exc
        raise ToolError(f"The map data service is unavailable: {exc}") from exc


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line ('as the crow flies') distance in km on the Earth's surface
    (haversine formula).  Real walking or driving distance is longer."""
    r = 6371.0  # mean Earth radius in km
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * \
        math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)), 2)


# Raw OSM tags worth passing on for a facility; everything else is dropped.
_USEFUL_TAGS = ("phone", "emergency", "beds", "opening_hours", "operator")


def _slim_amenity(item: dict, from_lat: Optional[float], from_lon: Optional[float]) -> dict:
    """One facility, cut down to what a model needs."""
    tags = item.get("tags") or {}
    slim: dict[str, Any] = {
        # None = no name in OSM (unknown, not nameless)
        "name": item.get("name"),
        "type": item["type"],
        "lat": round(item["lat"], 5),
        "lon": round(item["lon"], 5),
    }
    if from_lat is not None and from_lon is not None:
        slim["distance_km"] = _distance_km(
            from_lat, from_lon, item["lat"], item["lon"])
    details = {key: tags[key] for key in _USEFUL_TAGS if tags.get(key)}
    if details:
        slim["details"] = details
    return slim


# ── Tools: places ─────────────────────────────────────────────────────────────

@mcp.tool(annotations=_read_only("Find a place"))
async def resolve_place(
    place_name: Annotated[
        str,
        Field(min_length=1, max_length=200,
              description="A place in Nepal: village, town, landmark or trek point, "
                          "e.g. 'Namche Bazaar', 'Chhatradev', 'Everest Base Camp'."),
    ],
) -> dict:
    """Turn a Nepal place name into coordinates and its district / municipality.

    Use this first whenever the user names a place. status is one of:
      - "found": use match.lat / match.lon with the other tools.
      - "ambiguous": several places share the name; ask the user which of
        the options they mean, do not pick one yourself.
      - "not_found": no such place is known; ask the user to spell it
        differently or name a nearby town.
    """
    data = await _ask_geo_data(geo_client.resolve_place(place_name), "resolve_place")

    if data.get("clarification_needed") or data.get("ambiguous"):
        options = data.get("options") or [
            {"label": c["name"], "lat": c["lat"], "lon": c["lon"]} for c in data.get("candidates", [])[:5]
        ]
        return {
            "query": place_name,
            "status": "ambiguous",
            "options": [
                {"label": o["label"], "lat": o["lat"], "lon": o["lon"]} for o in options[:5]
            ],
        }

    best = data.get("best_match")
    if not best:
        return {"query": place_name, "status": "not_found"}

    return {
        "query": place_name,
        "status": "found",
        "match": {
            "name": best["name"],
            "lat": best["lat"],
            "lon": best["lon"],
            "type": best["type"],
            "province": best.get("province"),
            "district": best.get("district"),
            "local_level": best.get("local_level"),
            "ward": best.get("ward"),
            "source": best.get("source"),   # curated, tlf-geo or nominatim
        },
    }


@mcp.tool(annotations=_read_only("Describe a location"))
async def get_place_profile(
    lat: Annotated[float, Field(ge=26.3, le=30.5, description="Latitude (Nepal: about 26.3 to 30.5)")],
    lon: Annotated[float, Field(ge=80.0, le=88.3, description="Longitude (Nepal: about 80.0 to 88.3)")],
) -> dict:
    """Administrative profile of a point in Nepal: province, district,
    municipality (local level), ward, and 2021 census population.

    local_level_code can be passed to find_amenities_in_area to search the
    whole municipality. When partial is true, notes say which fields are
    unknown; unknown is not zero.
    """
    data = await _ask_geo_data(geo_client.get_profile(lat, lon), "get_place_profile")
    admin = data.get("admin_unit", {})
    demo = data.get("demographics", {})
    return {
        "province": admin.get("province"),
        "district": admin.get("district"),
        "local_level": admin.get("local_level"),
        "local_level_type": admin.get("local_level_type"),
        "local_level_code": admin.get("local_level_code"),
        "ward": admin.get("ward"),
        "population_2021": demo.get("population"),
        "households_2021": demo.get("households"),
        "partial": data.get("partial", False),
        "notes": data.get("notes", []),
    }


# ── Tools: facilities (amenities) ─────────────────────────────────────────────

@mcp.tool(annotations=_read_only("Facilities near a point"))
async def find_amenities_nearby(
    lat: Annotated[float, Field(ge=26.3, le=30.5, description="Latitude of the centre point")],
    lon: Annotated[float, Field(ge=80.0, le=88.3, description="Longitude of the centre point")],
    radius_km: Annotated[float, Field(
        ge=0.5, le=25, description="Search radius in km (0.5 to 25)")] = 5,
    per_category: Annotated[int, Field(
        ge=1, le=10, description="Nearest facilities to list per category (1 to 10)")] = 3,
) -> dict:
    """Disaster-relevant facilities around a point: health (hospitals, health
    posts, pharmacies), emergency (police, fire), evacuation (shelters, open
    spaces), infrastructure (helipads, airports), food and water, and more.

    For each category: how many were found, and the nearest ones with their
    straight-line distance in km. Mapping in rural Nepal is incomplete:
    a missing facility may still exist, so always pass on data_warning.
    """
    data = await _ask_geo_data(
        geo_client.get_amenities(lat, lon, int(
            radius_km * 1000)), "find_amenities_nearby"
    )

    categories = {}
    for name, items in data.get("categories", {}).items():
        slim = [_slim_amenity(item, lat, lon) for item in items]
        slim.sort(key=lambda a: a["distance_km"])
        categories[name] = {"total": len(
            items), "nearest": slim[:per_category]}

    return {
        "center": {"lat": lat, "lon": lon},
        "radius_km": radius_km,
        "categories": categories,
        "data_as_of": data.get("data_as_of"),
        "data_warning": data.get("data_warning"),
    }


@mcp.tool(annotations=_read_only("Facilities in a municipality"))
async def find_amenities_in_area(
    local_level_code: Annotated[
        str,
        Field(pattern=r"^\d{3,6}$",
              description="Official local level (municipality) code, e.g. '11103'. "
                          "Get it from get_place_profile."),
    ],
    per_category: Annotated[int, Field(
        ge=1, le=10, description="Facilities to list per category (1 to 10)")] = 3,
    near_lat: Annotated[Optional[float], Field(
        ge=26.3, le=30.5, description="Optional: list the facilities nearest this latitude first")] = None,
    near_lon: Annotated[Optional[float], Field(
        ge=80.0, le=88.3, description="Optional: list the facilities nearest this longitude first")] = None,
) -> dict:
    """Disaster-relevant facilities inside one whole municipality (local level):
    counts per category and type, plus a few examples per category.

    Give near_lat / near_lon (both) to list the ones nearest to a point first.
    Always pass on data_warning: missing facilities may still exist.
    """
    if (near_lat is None) != (near_lon is None):
        raise ToolError(
            "Invalid request: give both near_lat and near_lon, or neither.")

    data = await _ask_geo_data(
        geo_client.get_area_amenities(
            local_level_code, per_category, near_lat, near_lon),
        "find_amenities_in_area",
    )

    categories = {
        name: [_slim_amenity(item, near_lat, near_lon)
               for item in items[:per_category]]
        for name, items in data.get("categories", {}).items()
    }
    summary = data.get("summary", {})
    area = data.get("area", {})
    return {
        "local_level_code": local_level_code,
        "area_km2": area.get("area_km2"),
        "total": summary.get("total"),
        "by_category": summary.get("by_category", {}),
        "by_type": summary.get("by_type", {}),
        "examples": categories,
        "data_as_of": data.get("data_as_of"),
        "data_warning": data.get("data_warning"),
    }


# ── Tools: trek routes ────────────────────────────────────────────────────────

@mcp.tool(annotations=_read_only("Search trekking routes"))
async def search_routes(
    query: Annotated[
        Optional[str],
        Field(description="Part of a route's name or short code, e.g. 'annapurna', "
                          "'manaslu', 'AC'. Leave empty to list the longest routes."),
    ] = None,
    limit: Annotated[
        int,
        Field(ge=1, le=20, description="Maximum number of routes to return (1-20)."),
    ] = 5,
) -> dict:
    """Find hiking and trekking routes in Nepal that are mapped in OpenStreetMap.

    Returns each route's name, short code, length in km, whether it is one
    continuous line, and its relation_id (use it with get_route_details, or to
    show the route on a map). Routes show where a trek goes, not an itinerary:
    days, stages, permits and conditions are not included.
    """
    data = await _ask_geo_data(geo_client.search_routes(query=query, limit=limit), "search_routes")

    # Keep only what a model needs: no bounding boxes, no URLs, no geometry.
    routes = [
        {
            "relation_id": r["relation_id"],
            "name": r["name_en"] or r["name"],
            "ref": r["ref"],
            "length_km": r["length_km"],
            # > 1: gaps or side branches in OSM
            "num_parts": r["num_parts"],
            "continuous": r["continuous"],
        }
        for r in data["routes"]
    ]

    return {
        "query": query,
        "count": len(routes),
        "routes": routes,
        "data_as_of": data["data_as_of"],
        "data_warning": data["data_warning"],
    }


@mcp.tool(annotations=_read_only("Trek route details"))
async def get_route_details(
    relation_id: Annotated[int, Field(gt=0, description="The route's relation_id, from search_routes")],
) -> dict:
    """Details of one trekking route: name, length, start and end points (for
    continuous routes), the area it covers, and its OpenStreetMap description.

    The route's line itself is not returned. To show it to the user, return
    the map reference: a map app draws it from geo-data's /routes endpoint.
    """
    data = await _ask_geo_data(geo_client.get_route(relation_id, detail="low"), "get_route_details")

    def point(geojson: Optional[dict]) -> Optional[dict]:
        # GeoJSON points are [lon, lat]: note the order.
        if not geojson:
            return None
        lon, lat = geojson["coordinates"][:2]
        return {"lat": round(lat, 5), "lon": round(lon, 5)}

    west, south, east, north = data["bbox"]
    return {
        "relation_id": data["relation_id"],
        "name": data["name_en"] or data["name"],
        "ref": data["ref"],
        "length_km": data["length_km"],
        "num_parts": data["num_parts"],
        "continuous": data["continuous"],
        "start": point(data.get("start_point")),
        "end": point(data.get("end_point")),
        "area": {"west": west, "south": south, "east": east, "north": north},
        "description": data.get("description"),
        "osm_url": data["osm_url"],
        "map": {"type": "route", "relation_id": data["relation_id"]},
        "data_as_of": data["data_as_of"],
        "data_warning": data["data_warning"],
    }


# ── Health check (plain HTTP, not MCP) ───────────────────────────────────────
# GET /health answers {"status": "ok"} while the server runs.  Docker uses it to
# know the container is alive.  It does not check geo-data: geo-mcp itself can be
# healthy while geo-data is down (its tools then return a clear error).

@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "geo-mcp", "version": mcp.version})


# ── Start the server ──────────────────────────────────────────────────────────

def build_app():
    """
    The web application: MCP at MCP_PATH, plus /health.
    With MCP_API_KEYS set, it is wrapped in ApiKeyMiddleware.
    """
    app = mcp.streamable_http_app(
        streamable_http_path=config.MCP_PATH,
        host=config.MCP_HOST,   # 127.0.0.1 turns on the SDK's DNS-rebinding guard
    )
    key_hashes = parse_key_hashes(config.MCP_API_KEYS)
    if key_hashes:
        app.add_middleware(
            ApiKeyMiddleware, key_hashes=key_hashes, protected_path=config.MCP_PATH)
        logger.info("API keys required (%d client(s): %s)", len(
            key_hashes), ", ".join(sorted(key_hashes.values())))
    else:
        logger.warning(
            "MCP_API_KEYS is empty: NO authentication. Fine for local development only.")
    if config.MCP_RATE_LIMIT_PER_MIN > 0:
        logger.info("Rate limit: %d tool calls per minute per client",
                    config.MCP_RATE_LIMIT_PER_MIN)
    else:
        logger.warning("Rate limit is OFF (MCP_RATE_LIMIT_PER_MIN=0)")
    return app


def main() -> None:
    import uvicorn

    app = build_app()
    logger.info(
        "geo-mcp listening on http://%s:%s%s (geo-data: %s)",
        config.MCP_HOST, config.MCP_PORT, config.MCP_PATH, config.GEO_DATA_URL,
    )
    uvicorn.run(app, host=config.MCP_HOST, port=config.MCP_PORT,
                log_level=config.LOG_LEVEL.lower())


if __name__ == "__main__":
    main()
