"""
Tests for app/security.py: API keys (HTTP level) and rate limiting (MCP level).

API-key tests send real HTTP requests to the web app with Starlette's
TestClient (no network, but the full middleware stack runs).
"""
import pytest
from starlette.testclient import TestClient

from app import config, server
from app.security import RATE_LIMIT_ERROR_CODE, hash_key, parse_key_hashes
from mcp import Client
from mcp.shared.exceptions import MCPError

KEY = "geomcp_test_key_0123456789abcdefghijklmnopqrstuvwxyz"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}}}
HEADERS = {"Content-Type": "application/json",
           "Accept": "application/json, text/event-stream"}


# ── key storage ───────────────────────────────────────────────────────────────

class TestKeyParsing:
    def test_hash_is_64_hex_characters(self):
        digest = hash_key(KEY)
        assert len(digest) == 64 and digest == hash_key(
            KEY)      # same key, same hash
        assert KEY not in digest

    def test_parse_several_clients(self):
        setting = f"a:{hash_key('k1')}, b:{hash_key('k2')}"
        assert parse_key_hashes(setting) == {
            hash_key("k1"): "a", hash_key("k2"): "b"}

    def test_empty_setting_means_no_keys(self):
        assert parse_key_hashes("") == {}

    @pytest.mark.parametrize("bad", ["no-colon", "name:tooshort", ":" + "a" * 64, "x:" + "z" * 64])
    def test_malformed_entries_stop_startup(self, bad):
        with pytest.raises(ValueError):
            parse_key_hashes(bad)


# ── API key middleware (HTTP) ─────────────────────────────────────────────────

@pytest.fixture
def protected_app(monkeypatch):
    monkeypatch.setattr(config, "MCP_API_KEYS", f"tester:{hash_key(KEY)}")
    with TestClient(server.build_app(), base_url="http://127.0.0.1:8004") as client:
        yield client


class TestApiKeys:
    def test_no_key_is_rejected(self, protected_app):
        response = protected_app.post("/mcp", json=INIT, headers=HEADERS)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")

    def test_wrong_key_is_rejected(self, protected_app):
        response = protected_app.post(
            "/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer geomcp_nope"})
        assert response.status_code == 401

    def test_wrong_scheme_is_rejected(self, protected_app):
        response = protected_app.post(
            "/mcp", json=INIT, headers={**HEADERS, "Authorization": f"Basic {KEY}"})
        assert response.status_code == 401

    def test_right_key_is_accepted(self, protected_app):
        response = protected_app.post(
            "/mcp", json=INIT, headers={**HEADERS, "Authorization": f"Bearer {KEY}"})
        assert response.status_code == 200

    def test_health_needs_no_key(self, protected_app):
        assert protected_app.get("/health").status_code == 200

    def test_without_keys_configured_auth_is_off(self, monkeypatch):
        monkeypatch.setattr(config, "MCP_API_KEYS", "")
        with TestClient(server.build_app(), base_url="http://127.0.0.1:8004") as client:
            assert client.post("/mcp", json=INIT,
                               headers=HEADERS).status_code == 200


# ── rate limiting (MCP) ───────────────────────────────────────────────────────

class TestRateLimit:
    async def test_limit_applies_to_tool_calls_only(self, monkeypatch):
        server.rate_limiter.per_minute = 2
        fake = {"source": "osm", "data_as_of": "d", "query": None,
                "count": 0, "routes": [], "data_warning": "w"}
        monkeypatch.setattr("app.geo_client.search_routes",
                            lambda **kw: _async(fake))

        async with Client(server.mcp) as client:
            for _ in range(5):                       # listing tools is never counted
                await client.list_tools()
            await client.call_tool("search_routes", {})
            await client.call_tool("search_routes", {})
            with pytest.raises(MCPError) as caught:
                await client.call_tool("search_routes", {})
        assert caught.value.error.code == RATE_LIMIT_ERROR_CODE
        assert "at most 2 tool calls per minute" in caught.value.error.message

    async def test_zero_turns_the_limit_off(self, monkeypatch):
        server.rate_limiter.per_minute = 0
        fake = {"source": "osm", "data_as_of": "d", "query": None,
                "count": 0, "routes": [], "data_warning": "w"}
        monkeypatch.setattr("app.geo_client.search_routes",
                            lambda **kw: _async(fake))
        async with Client(server.mcp) as client:
            for _ in range(10):
                result = await client.call_tool("search_routes", {})
                assert not result.is_error


async def _async(value):
    return value
