# services/geo-data/app/routes_client.py
"""
Database queries for trek / hiking routes.

Reads the "trek_routes" table built by sql/trek_routes.sql
(one row per OSM hiking route relation, pieces already merged).

Public API:
    search_routes(q, limit, include_unnamed) -> list[dict]
    get_route(relation_id, detail)           -> dict | None

Both raise DBError (from db_client) if the database query fails.

This file only TALKS TO THE DATABASE.  It knows nothing about HTTP:
turning results into responses is the job of main.py.
"""
import logging
from typing import Any, Optional

import psycopg.errors

from app.db_client import DBError, get_pool

logger = logging.getLogger("geo-data.routes")

# How much to simplify route lines before sending them out, in degrees.
# 0.0005 degrees is roughly 50 m: invisible on a normal map, but it cuts the
# number of points in a long trek from thousands to a few hundred.
SIMPLIFY_TOLERANCE_DEG = {
    "low": 0.0005,
    "full": 0.0,        # 0 = no simplification, every point is kept
}

# Columns every route result contains (shared by both queries below).
# ST_XMin / ST_YMin / ... read the corners of the route's bounding box:
# the smallest rectangle (west, south, east, north) that contains the route.
_SUMMARY_COLUMNS = """
    relation_id,
    name,
    name_en,
    ref,
    route,
    network,
    from_name,
    to_name,
    length_km,
    num_parts,
    ST_XMin(geom) AS west,
    ST_YMin(geom) AS south,
    ST_XMax(geom) AS east,
    ST_YMax(geom) AS north
"""

# Search by name, English name or ref (e.g. "AC" for Annapurna Circuit).
# %(...)s are placeholders: psycopg fills them in safely, so user text can
# never be run as SQL (this is what prevents "SQL injection").
_SEARCH_SQL = f"""
SELECT {_SUMMARY_COLUMNS}
FROM trek_routes
WHERE (%(q)s::text IS NULL
       OR name    ILIKE %(pattern)s
       OR name_en ILIKE %(pattern)s
       OR ref     ILIKE %(pattern)s)
  AND (%(include_unnamed)s OR name IS NOT NULL OR name_en IS NOT NULL)
ORDER BY length_km DESC
LIMIT %(limit)s
"""

# One route by its OSM relation id, with its line as GeoJSON.
#   ST_Simplify(geom, tolerance, true): remove points closer than `tolerance`
#       to the line; `true` keeps tiny parts instead of deleting them.
#   ST_AsGeoJSON(..., 6): convert to GeoJSON text with 6 decimals (~10 cm).
#   ::json: tell psycopg it is JSON, so Python receives a dict, not a string.
#   Start/end points only make sense for a continuous route (num_parts = 1).
_GET_SQL = f"""
SELECT {_SUMMARY_COLUMNS},
       description,
       wikidata,
       roundtrip,
       ST_AsGeoJSON(
           CASE WHEN %(tolerance)s > 0
                THEN ST_Simplify(geom, %(tolerance)s, true)
                ELSE geom
           END,
           6
       )::json AS geometry,
       CASE WHEN num_parts = 1
            THEN ST_AsGeoJSON(ST_StartPoint(ST_GeometryN(geom, 1)), 6)::json
       END AS start_point,
       CASE WHEN num_parts = 1
            THEN ST_AsGeoJSON(ST_EndPoint(ST_GeometryN(geom, 1)), 6)::json
       END AS end_point
FROM trek_routes
WHERE relation_id = %(relation_id)s
"""


def _escape_like(text: str) -> str:
    """
    In ILIKE patterns, % means "anything" and _ means "any one character".
    If the user's search text contains them, escape them so they are matched
    literally (searching "50%" should find "50%", not everything).
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_summary(row: dict[str, Any]) -> dict:
    """Turn a database row into the plain dict the API will return."""
    return {
        "relation_id": row["relation_id"],
        "name": row["name"],
        "name_en": row["name_en"],
        "ref": row["ref"],
        "route": row["route"],
        "network": row["network"],
        "from_name": row["from_name"],
        "to_name": row["to_name"],
        "length_km": float(row["length_km"]),
        "num_parts": row["num_parts"],
        "continuous": row["num_parts"] == 1,
        "bbox": [row["west"], row["south"], row["east"], row["north"]],
        "osm_url": f"https://www.openstreetmap.org/relation/{row['relation_id']}",
    }


async def search_routes(
    q: Optional[str] = None,
    limit: int = 20,
    include_unnamed: bool = False,
) -> list[dict]:
    """
    List routes, longest first.  If q is given, only routes whose name,
    English name or ref contains q (case-insensitive).
    Unnamed routes are left out unless include_unnamed is True.
    """
    q = q.strip() if q else None
    params = {
        "q": q or None,
        "pattern": f"%{_escape_like(q)}%" if q else None,
        "include_unnamed": include_unnamed,
        "limit": limit,
    }
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(_SEARCH_SQL, params)
                rows = await cur.fetchall()
    except psycopg.errors.UndefinedTable as exc:
        logger.error("trek_routes table is missing: %s", exc)
        raise DBError(
            "trek_routes table not found; run sql/trek_routes.sql") from exc
    except Exception as exc:
        logger.error("Route search failed: %s", exc)
        raise DBError(f"Route search failed: {exc}") from exc

    return [_row_to_summary(r) for r in rows]


async def get_route(relation_id: int, detail: str = "low") -> Optional[dict]:
    """
    One route with its geometry as GeoJSON.
    detail="low" simplifies the line (small response), "full" keeps every point.
    Returns None if no route has this relation id.
    """
    if detail not in SIMPLIFY_TOLERANCE_DEG:
        raise ValueError(
            f"detail must be one of {sorted(SIMPLIFY_TOLERANCE_DEG)}")

    params = {
        "relation_id": relation_id,
        "tolerance": SIMPLIFY_TOLERANCE_DEG[detail],
    }
    try:
        pool = await get_pool()
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(_GET_SQL, params)
                row = await cur.fetchone()
    except psycopg.errors.UndefinedTable as exc:
        logger.error("trek_routes table is missing: %s", exc)
        raise DBError(
            "trek_routes table not found; run sql/trek_routes.sql") from exc
    except Exception as exc:
        logger.error("Route lookup failed for %s: %s", relation_id, exc)
        raise DBError(f"Route lookup failed: {exc}") from exc

    if row is None:
        return None

    result = _row_to_summary(row)
    result.update({
        "description": row["description"],
        "wikidata": row["wikidata"],
        "roundtrip": row["roundtrip"] == "yes" if row["roundtrip"] else None,
        "detail": detail,
        "geometry": row["geometry"],
        "start_point": row["start_point"],
        "end_point": row["end_point"],
    })
    return result
