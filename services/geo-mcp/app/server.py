# services/geo-mcp/app/server.py
"""
geo-mcp: an MCP server that offers geo-data's Nepal geography as tools.

Rules (see the project whiteboard):
  - Thin adapter: no database code here; every tool calls geo-data via geo_client.
  - Shaped for an LLM: tools return short summaries and ids, never long
    coordinate lists (a map frontend fetches geometry from geo-data directly).

Run locally (from services/geo-mcp):
    .\\mcpenv\\Scripts\\python.exe -m app.server
Then connect an MCP client (e.g. MCP Inspector) to  http://127.0.0.1:8004/mcp
"""
import logging
from typing import Annotated, Optional

from pydantic import Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app import config, geo_client

logging.basicConfig(
    level=config.LOG_LEVEL,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("geo-mcp")


# ── The server ────────────────────────────────────────────────────────────────
# "instructions" is sent to every client when it connects; AI apps usually show
# it to the model, so it explains how to use these tools well.
mcp = MCPServer(
    name="geo-mcp",
    version="0.1.0",
    instructions=(
        "Grounded geography for Nepal from OpenStreetMap, served by the "
        "nepal-map-agent geo-data service. Use these tools instead of guessing "
        "places, routes or distances. Missing data means 'unknown', not 'none': "
        "always pass on each result's data_warning to the user."
    ),
)


# ── Tools ─────────────────────────────────────────────────────────────────────

@mcp.tool(
    annotations=ToolAnnotations(
        title="Search trekking routes",
        read_only_hint=True,     # only reads data, changes nothing
        open_world_hint=False,   # answers come from our own database, not the open web
    ),
)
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
    continuous line, and its relation_id (use the relation_id to show the
    route on a map). Routes show where a trek goes, not an itinerary: days,
    stages, permits and conditions are not included.
    """
    try:
        data = await geo_client.search_routes(query=query, limit=limit)
    except geo_client.GeoDataError as exc:
        logger.warning("search_routes failed: %s", exc)
        # ToolError = a failure we expected.  The SDK sends the client an error
        # result WITH this message, so the model can tell the user what happened.
        # (Any other exception counts as a crash: its text is hidden from the client.)
        raise ToolError(f"The map data service is unavailable: {exc}") from exc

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


# ── Start the server ──────────────────────────────────────────────────────────

def main() -> None:
    logger.info(
        "geo-mcp listening on http://%s:%s%s (geo-data: %s)",
        config.MCP_HOST, config.MCP_PORT, config.MCP_PATH, config.GEO_DATA_URL,
    )
    mcp.run(
        transport="streamable-http",
        host=config.MCP_HOST,
        port=config.MCP_PORT,
        streamable_http_path=config.MCP_PATH,
    )


if __name__ == "__main__":
    main()
