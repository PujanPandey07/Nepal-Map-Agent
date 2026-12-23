"""
Tests for geo-mcp.

How they work:
  - A real MCP client (mcp.Client) connects to our server object IN-PROCESS:
    the same initialize / tools/list / tools/call messages as over HTTP, but
    without starting a web server.
  - geo-data is never called: the functions in app.geo_client are replaced by
    fakes (AsyncMock) that return prepared answers, or raise GeoDataError.
  - geo_client itself is tested with httpx's MockTransport: a fake network that
    answers requests with prepared responses.

So the whole suite runs offline in about a second.
"""
import json
from functools import partial
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp import Client

from app import geo_client
from app.geo_client import GeoDataError
from app.server import _distance_km, mcp


# ── helpers ───────────────────────────────────────────────────────────────────

async def call(tool: str, arguments: dict):
    """Call one tool through a real MCP client; return (is_error, data or text)."""
    async with Client(mcp) as client:
        result = await client.call_tool(tool, arguments)
    text = result.content[0].text
    if result.is_error:
        return True, text
    return False, json.loads(text)


def fake(name: str, **kwargs):
    """Replace app.geo_client.<name> with an AsyncMock for the duration of a test."""
    return patch(f"app.geo_client.{name}", new=AsyncMock(**kwargs))


# ── sample geo-data answers (shaped like the real ones) ───────────────────────

NAMCHE = {
    "name": "Namche Bazaar, Solukhumbu, Nepal", "short_name": "Namche Bazaar",
    "lat": 27.8053, "lon": 86.7106, "type": "village", "importance": 1.0,
    "address": {}, "source": "curated", "province": "Koshi Province",
    "district": "Solukhumbu", "local_level": "Khumbupasanglahmu", "ward": 5,
}

AMENITIES = {
    "source": "postgis", "data_as_of": "2026-12-20", "radius_m": 5000,
    "data_warning": "OSM data may be incomplete.",
    "totals": {"health": 3, "evacuation_sites": 0},
    "categories": {
        "health": [
            # deliberately NOT in distance order
            {"name": "Far Hospital", "type": "hospital", "category": "health",
             "lat": 27.85, "lon": 86.75, "tags": {"beds": "15", "wheelchair": "no"}},
            {"name": "Near Clinic", "type": "clinic", "category": "health",
             "lat": 27.8055, "lon": 86.7110, "tags": {}},
            {"name": None, "type": "pharmacy", "category": "health",
             "lat": 27.81, "lon": 86.72, "tags": {"phone": "+977-1"}},
        ],
        "evacuation_sites": [],
    },
}


# ── the tool list ─────────────────────────────────────────────────────────────

class TestToolList:
    async def test_six_tools_are_offered(self):
        async with Client(mcp) as client:
            tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {
            "resolve_place", "get_place_profile", "find_amenities_nearby",
            "find_amenities_in_area", "search_routes", "get_route_details",
        }

    async def test_every_tool_is_read_only_and_described(self):
        async with Client(mcp) as client:
            tools = (await client.list_tools()).tools
        for t in tools:
            assert t.annotations.read_only_hint is True, t.name
            assert len(t.description) > 40, t.name

    async def test_schema_carries_parameter_rules(self):
        async with Client(mcp) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
        limit = tools["search_routes"].input_schema["properties"]["limit"]
        assert limit["minimum"] == 1 and limit["maximum"] == 20
        assert "place_name" in tools["resolve_place"].input_schema["required"]


# ── resolve_place ─────────────────────────────────────────────────────────────

class TestResolvePlace:
    async def test_found(self):
        answer = {"query": "Namche", "ambiguous": False, "clarification_needed": False,
                  "best_match": NAMCHE, "candidates": [NAMCHE], "options": []}
        with fake("resolve_place", return_value=answer):
            is_error, data = await call("resolve_place", {"place_name": "Namche"})
        assert not is_error
        assert data["status"] == "found"
        assert data["match"]["lat"] == 27.8053
        assert data["match"]["district"] == "Solukhumbu"

    async def test_ambiguous_returns_options(self):
        answer = {"query": "Durbar Square", "ambiguous": True, "clarification_needed": True,
                  "best_match": None, "candidates": [],
                  "options": [{"id": "1", "label": "Kathmandu Durbar Square", "lat": 27.70, "lon": 85.31},
                              {"id": "2", "label": "Patan Durbar Square", "lat": 27.67, "lon": 85.33}]}
        with fake("resolve_place", return_value=answer):
            _, data = await call("resolve_place", {"place_name": "Durbar Square"})
        assert data["status"] == "ambiguous"
        assert [o["label"] for o in data["options"]] == [
            "Kathmandu Durbar Square", "Patan Durbar Square"]

    async def test_not_found(self):
        answer = {"query": "zzz", "ambiguous": False, "clarification_needed": False,
                  "best_match": None, "candidates": [], "options": []}
        with fake("resolve_place", return_value=answer):
            _, data = await call("resolve_place", {"place_name": "zzz"})
        assert data == {"query": "zzz", "status": "not_found"}

    async def test_empty_name_is_rejected_before_calling_geo_data(self):
        with fake("resolve_place") as mock:
            is_error, _ = await call("resolve_place", {"place_name": ""})
        assert is_error
        mock.assert_not_awaited()


# ── get_place_profile ─────────────────────────────────────────────────────────

class TestPlaceProfile:
    async def test_profile_is_flattened(self):
        answer = {"source": "tlf-geo-profiler", "partial": False, "notes": [],
                  "admin_unit": {"province": "Koshi Province", "district": "Solukhumbu",
                                 "local_level": "Khumbupasanglahmu", "local_level_type": "rural_municipality",
                                 "local_level_code": "11103", "ward": 5, "tole": None},
                  "demographics": {"population": 1255, "households": 418}}
        with fake("get_profile", return_value=answer):
            _, data = await call("get_place_profile", {"lat": 27.8053, "lon": 86.7106})
        assert data["local_level_code"] == "11103"
        assert data["population_2021"] == 1255
        assert "tole" not in data

    async def test_point_outside_nepal_range_is_rejected(self):
        with fake("get_profile") as mock:
            is_error, text = await call("get_place_profile", {"lat": 40.0, "lon": 86.0})
        assert is_error and "lat" in text
        mock.assert_not_awaited()


# ── find_amenities_nearby ─────────────────────────────────────────────────────

class TestAmenitiesNearby:
    async def test_sorted_by_distance_and_cut(self):
        with fake("get_amenities", return_value=AMENITIES) as mock:
            _, data = await call("find_amenities_nearby",
                                 {"lat": 27.8053, "lon": 86.7106, "radius_km": 5, "per_category": 2})
        mock.assert_awaited_once_with(
            27.8053, 86.7106, 5000)      # km -> metres
        health = data["categories"]["health"]
        # all counted...
        assert health["total"] == 3
        assert [a["name"] for a in health["nearest"]] == [
            "Near Clinic", None]   # ...2 nearest listed
        assert health["nearest"][0]["distance_km"] < health["nearest"][1]["distance_km"]
        assert data["data_warning"]

    async def test_only_useful_tags_are_kept(self):
        with fake("get_amenities", return_value=AMENITIES):
            _, data = await call("find_amenities_nearby",
                                 {"lat": 27.8053, "lon": 86.7106, "per_category": 3})
        hospital = next(
            a for a in data["categories"]["health"]["nearest"] if a["name"] == "Far Hospital")
        # "wheelchair" dropped
        assert hospital["details"] == {"beds": "15"}


# ── find_amenities_in_area ────────────────────────────────────────────────────

class TestAmenitiesInArea:
    async def test_area_summary(self):
        answer = {**AMENITIES, "area": {"area_km2": 1536.19, "centroid": {"lat": 27.9, "lon": 86.8}},
                  "summary": {"total": 3, "by_category": {"health": 3}, "by_type": {"hospital": 1}},
                  "truncated": {"health": False}, "top_n": 2}
        with fake("get_area_amenities", return_value=answer) as mock:
            _, data = await call("find_amenities_in_area", {"local_level_code": "11103", "per_category": 2})
        mock.assert_awaited_once_with("11103", 2, None, None)
        assert data["area_km2"] == 1536.19
        assert data["total"] == 3
        assert len(data["examples"]["health"]) == 2

    async def test_needs_both_near_coordinates(self):
        with fake("get_area_amenities") as mock:
            is_error, text = await call("find_amenities_in_area",
                                        {"local_level_code": "11103", "near_lat": 27.8})
        assert is_error and "both near_lat and near_lon" in text
        mock.assert_not_awaited()

    async def test_code_must_be_digits(self):
        is_error, _ = await call("find_amenities_in_area", {"local_level_code": "abc"})
        assert is_error


# ── routes ────────────────────────────────────────────────────────────────────

ROUTE = {"relation_id": 1187310, "name": "Annapurna Circuit", "name_en": None, "ref": "AC",
         "route": "hiking", "network": "nwn", "from_name": None, "to_name": None,
         "length_km": 238.76, "num_parts": 12, "continuous": False,
         "bbox": [83.59, 28.25, 84.41, 28.84],
         "osm_url": "https://www.openstreetmap.org/relation/1187310"}


class TestRoutes:
    async def test_search_is_slimmed(self):
        answer = {"source": "osm", "data_as_of": "2026-12-20", "query": "annapurna",
                  "count": 1, "routes": [ROUTE], "data_warning": "w"}
        with fake("search_routes", return_value=answer):
            _, data = await call("search_routes", {"query": "annapurna"})
        assert data["routes"] == [{"relation_id": 1187310, "name": "Annapurna Circuit", "ref": "AC",
                                   "length_km": 238.76, "num_parts": 12, "continuous": False}]

    async def test_details_swap_geojson_order_and_drop_geometry(self):
        answer = {**ROUTE, "num_parts": 1, "continuous": True, "source": "osm",
                  "data_as_of": "2026-12-20", "data_warning": "w", "description": "permit required",
                  "wikidata": None, "roundtrip": None, "detail": "low",
                  "geometry": {"type": "MultiLineString", "coordinates": [[[84.37, 28.25], [83.73, 28.78]]]},
                  # [lon, lat]
                  "start_point": {"type": "Point", "coordinates": [84.37, 28.25]},
                  "end_point": {"type": "Point", "coordinates": [83.73, 28.78]}}
        with fake("get_route", return_value=answer):
            _, data = await call("get_route_details", {"relation_id": 1187310})
        # swapped to lat/lon
        assert data["start"] == {"lat": 28.25, "lon": 84.37}
        # no long line for the LLM
        assert "geometry" not in data
        assert data["map"] == {"type": "route", "relation_id": 1187310}

    async def test_limit_above_20_is_rejected(self):
        is_error, text = await call("search_routes", {"limit": 25})
        assert is_error and "less than or equal to 20" in text


# ── how geo-data failures reach the model ─────────────────────────────────────

class TestErrors:
    @pytest.mark.parametrize("status_code, expected_prefix", [
        (404, "Not found"),
        (422, "Invalid request"),
        (502, "The map data service is unavailable"),
        # could not reach geo-data
        (None, "The map data service is unavailable"),
    ])
    async def test_error_messages(self, status_code, expected_prefix):
        error = GeoDataError("geo-data said no", status_code)
        with fake("get_route", side_effect=error):
            is_error, text = await call("get_route_details", {"relation_id": 1})
        assert is_error
        assert expected_prefix in text
        # the real reason is passed on
        assert "geo-data said no" in text


# ── geo_client (fake network) ─────────────────────────────────────────────────

class TestGeoClient:
    @staticmethod
    def network(handler):
        """Make geo_client use a fake network that answers with handler(request)."""
        fake_client = partial(
            httpx.AsyncClient, transport=httpx.MockTransport(handler))
        return patch.object(geo_client.httpx, "AsyncClient", fake_client)

    async def test_builds_the_right_request(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"ok": True})

        with self.network(handler):
            assert await geo_client.search_routes("annapurna", limit=3) == {"ok": True}
        assert seen["url"].endswith("/routes?q=annapurna&limit=3")

    async def test_none_values_are_left_out(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            return httpx.Response(200, json={})

        with self.network(handler):
            await geo_client.search_routes(None, limit=5)
        assert "q=" not in seen["url"]

    async def test_post_sends_json_body(self):
        seen = {}

        def handler(request):
            seen["method"] = request.method
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={})

        with self.network(handler):
            await geo_client.get_area_amenities("11103", top_n=3)
        assert seen["method"] == "POST"
        assert seen["body"] == {
            "local_level_code": "11103", "top_n": 3}   # no None values

    async def test_422_detail_list_becomes_readable(self):
        def handler(request):
            return httpx.Response(422, json={"detail": [{"msg": "Input should be >= 1", "loc": ["query"]}]})

        with self.network(handler), pytest.raises(GeoDataError) as caught:
            await geo_client.search_routes("x", limit=0)
        assert caught.value.status_code == 422
        assert "Input should be >= 1" in str(caught.value)

    async def test_connection_failure(self):
        def handler(request):
            raise httpx.ConnectError("refused")

        with self.network(handler), pytest.raises(GeoDataError) as caught:
            await geo_client.search_routes("x")
        assert caught.value.status_code is None
        assert "Could not reach geo-data" in str(caught.value)

    async def test_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout("slow")

        with self.network(handler), pytest.raises(GeoDataError) as caught:
            await geo_client.search_routes("x")
        assert "did not answer within" in str(caught.value)


# ── helpers ───────────────────────────────────────────────────────────────────

def test_distance_km_namche_to_lukla():
    # Namche Bazaar -> Lukla is about 13 km in a straight line
    assert 12 < _distance_km(27.8053, 86.7106, 27.6870, 86.7310) < 14
