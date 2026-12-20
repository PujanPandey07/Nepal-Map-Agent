"""
Tests for the trek / hiking routes feature.

  app/routes_client.py   database queries (helpers tested directly)
  GET /routes            list / search routes
  GET /routes/{id}       one route with its GeoJSON line

Endpoint tests replace the database functions with fakes (AsyncMock), so they
run offline and fast.  The two integration tests at the bottom talk to the real
PostGIS and are skipped when it is not reachable.
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.db_client import DBError
from app.routes_client import _escape_like, _row_to_summary, get_route, search_routes
from tests.test_geo_data import _DB_SKIP

# ── shared sample data ────────────────────────────────────────────────────────
# Shaped exactly like routes_client._row_to_summary() output.

SAMPLE_SUMMARY = {
    "relation_id": 1187310,
    "name": "Annapurna Circuit",
    "name_en": None,
    "ref": "AC",
    "route": "hiking",
    "network": "nwn",
    "from_name": None,
    "to_name": None,
    "length_km": 238.76,
    "num_parts": 12,
    "continuous": False,
    "bbox": [83.79, 28.20, 84.45, 28.82],
    "osm_url": "https://www.openstreetmap.org/relation/1187310",
}

SAMPLE_DETAIL = {
    **SAMPLE_SUMMARY,
    "description": None,
    "wikidata": None,
    "roundtrip": None,
    "detail": "low",
    "geometry": {
        "type": "MultiLineString",
        "coordinates": [[[84.0, 28.3], [84.1, 28.4]], [[84.2, 28.5], [84.3, 28.6]]],
    },
    "start_point": None,       # not continuous -> no single start/end
    "end_point": None,
}

FAKE_DATE = AsyncMock(return_value="2026-10-29")


# ── unit tests: routes_client helpers (no DB, no HTTP) ────────────────────────

class TestRoutesClientHelpers:
    def test_escape_like_makes_wildcards_literal(self):
        assert _escape_like("50%") == "50\\%"
        assert _escape_like("a_b") == "a\\_b"
        assert _escape_like("plain") == "plain"

    def test_row_to_summary_adds_derived_fields(self):
        row = {
            "relation_id": 42, "name": "Test Trek", "name_en": None, "ref": None,
            "route": "hiking", "network": None, "from_name": None, "to_name": None,
            "length_km": 12.5, "num_parts": 1,
            "west": 85.0, "south": 27.0, "east": 85.5, "north": 27.5,
        }
        out = _row_to_summary(row)
        assert out["continuous"] is True
        assert out["bbox"] == [85.0, 27.0, 85.5, 27.5]
        assert out["osm_url"] == "https://www.openstreetmap.org/relation/42"
        assert isinstance(out["length_km"], float)

    def test_row_to_summary_gappy_route_not_continuous(self):
        row = {
            "relation_id": 7, "name": None, "name_en": None, "ref": None,
            "route": "foot", "network": None, "from_name": None, "to_name": None,
            "length_km": 3, "num_parts": 3,
            "west": 0, "south": 0, "east": 1, "north": 1,
        }
        assert _row_to_summary(row)["continuous"] is False

    async def test_get_route_rejects_unknown_detail_before_touching_db(self):
        with pytest.raises(ValueError):
            await get_route(1, detail="medium")


# ── endpoint tests: GET /routes ───────────────────────────────────────────────

class TestListRoutesEndpoint:
    async def test_list_returns_routes_and_metadata(self, client):
        with patch("app.main.search_routes", new=AsyncMock(return_value=[SAMPLE_SUMMARY])), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            resp = await client.get("/routes")
        assert resp.status_code == 200
        data = resp.json()
        assert data["source"] == "osm"
        assert data["data_as_of"] == "2026-10-29"
        assert data["query"] is None
        assert data["count"] == 1
        assert data["routes"][0]["name"] == "Annapurna Circuit"
        assert len(data["data_warning"]) > 0

    async def test_parameters_are_passed_to_routes_client(self, client):
        mock = AsyncMock(return_value=[])
        with patch("app.main.search_routes", new=mock), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            await client.get("/routes?q=annapurna&limit=5&include_unnamed=true")
        mock.assert_awaited_once_with(
            q="annapurna", limit=5, include_unnamed=True)

    async def test_no_match_is_200_with_zero_count(self, client):
        with patch("app.main.search_routes", new=AsyncMock(return_value=[])), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            resp = await client.get("/routes?q=zzz")
        assert resp.status_code == 200
        assert resp.json()["count"] == 0
        assert resp.json()["query"] == "zzz"

    @pytest.mark.parametrize("url", [
        "/routes?limit=0",              # below minimum
        "/routes?limit=101",            # above maximum
        "/routes?q=" + "x" * 101,       # search text too long
        "/routes?qq=annapurna",         # typo in parameter name
    ])
    async def test_invalid_parameters_return_422(self, client, url):
        resp = await client.get(url)
        assert resp.status_code == 422

    async def test_db_failure_returns_502(self, client):
        with patch("app.main.search_routes",
                   new=AsyncMock(side_effect=DBError("connection refused"))):
            resp = await client.get("/routes")
        assert resp.status_code == 502


# ── endpoint tests: GET /routes/{relation_id} ─────────────────────────────────

class TestRouteDetailEndpoint:
    async def test_detail_returns_geometry(self, client):
        with patch("app.main.get_route", new=AsyncMock(return_value=SAMPLE_DETAIL)), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            resp = await client.get("/routes/1187310")
        assert resp.status_code == 200
        data = resp.json()
        assert data["relation_id"] == 1187310
        assert data["geometry"]["type"] == "MultiLineString"
        assert data["continuous"] is False
        assert data["start_point"] is None
        assert len(data["data_warning"]) > 0

    async def test_detail_defaults_to_low(self, client):
        mock = AsyncMock(return_value=SAMPLE_DETAIL)
        with patch("app.main.get_route", new=mock), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            await client.get("/routes/1187310")
        mock.assert_awaited_once_with(1187310, detail="low")

    async def test_detail_full_is_passed_through(self, client):
        mock = AsyncMock(return_value={**SAMPLE_DETAIL, "detail": "full"})
        with patch("app.main.get_route", new=mock), \
                patch("app.main.get_data_as_of", new=FAKE_DATE):
            resp = await client.get("/routes/1187310?detail=full")
        assert resp.status_code == 200
        mock.assert_awaited_once_with(1187310, detail="full")

    async def test_unknown_route_returns_404(self, client):
        with patch("app.main.get_route", new=AsyncMock(return_value=None)):
            resp = await client.get("/routes/999999")
        assert resp.status_code == 404

    @pytest.mark.parametrize("url", [
        "/routes/1187310?detail=medium",    # not 'low' or 'full'
        "/routes/0",                        # id must be > 0
        "/routes/-5",
        "/routes/abc",                      # not a number
        "/routes/1187310?detial=full",      # typo in parameter name
    ])
    async def test_invalid_requests_return_422(self, client, url):
        resp = await client.get(url)
        assert resp.status_code == 422

    async def test_db_failure_returns_502(self, client):
        with patch("app.main.get_route",
                   new=AsyncMock(side_effect=DBError("connection refused"))):
            resp = await client.get("/routes/1187310")
        assert resp.status_code == 502


# ── integration tests: real PostGIS (skipped if not reachable) ────────────────
# These also need the trek_routes table: run sql/trek_routes.sql first.

class TestRoutesIntegration:
    @_DB_SKIP
    async def test_search_returns_real_routes(self):
        routes = await search_routes(limit=3)
        assert isinstance(routes, list)
        for r in routes:
            assert r["relation_id"] > 0
            assert r["num_parts"] >= 1
            assert len(r["bbox"]) == 4

    @_DB_SKIP
    async def test_longest_route_has_geometry(self):
        routes = await search_routes(limit=1)
        if not routes:
            pytest.skip("trek_routes is empty")
        route = await get_route(routes[0]["relation_id"])
        assert route is not None
        assert route["geometry"]["type"] == "MultiLineString"
