# geo-mcp microservice

An **MCP server** that offers the [geo-data](../geo-data/README.md) service's Nepal geography as **tools** for AI assistants: the disaster and tourism assistants of [nepal-map-agent](../../README.md), and any other MCP client (MCP Inspector, Claude Desktop, other agents).

It is a **thin adapter**: no database access of its own. Every tool calls geo-data's REST API and returns a short, LLM-friendly summary.

```
AI app (host) ── MCP client ──► geo-mcp (tools) ──HTTP──► geo-data (REST) ──SQL──► PostGIS
```

---

## 1. Design rules

- **Thin adapter**: only `app/geo_client.py` talks to geo-data; tools never use HTTP themselves.
- **Shaped for an LLM**: results are summaries with ids, distances and counts, never long coordinate lists. Route geometry is left to the map frontend, which fetches it from geo-data (`/routes/{id}`); tools return a map reference (`{"type": "route", "relation_id": ...}`) instead.
- **Unknown ≠ none**: `data_warning` from geo-data is passed on in every result that has one; `null` means unknown.
- **Read-only**: every tool is marked `read_only_hint=True`.
- **Protected**: optional API keys (HTTP level) and a per-client rate limit on tool calls (MCP level); see section 4.
- **Clear errors**: expected failures become `ToolError`s, whose message the model reads:
  - `Not found: ...` (geo-data answered 404, e.g. a point outside Nepal)
  - `Invalid request: ...` (other 4xx)
  - `The map data service is unavailable: ...` (geo-data down, too slow, or 5xx)
- **Same code everywhere**: all settings come from environment variables (`app/config.py`).

---

## 2. Tools

| Tool                                                                           | geo-data call          | Returns                                                                                                              |
| ------------------------------------------------------------------------------ | ---------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `resolve_place(place_name)`                                                    | `GET /resolve`         | `status`: `found` (lat/lon, district, local level, ward), `ambiguous` (options to ask the user about) or `not_found` |
| `get_place_profile(lat, lon)`                                                  | `GET /profile`         | province, district, local level **and its `local_level_code`**, ward, 2021 population and households                 |
| `find_amenities_nearby(lat, lon, radius_km=5, per_category=3)`                 | `GET /amenities`       | per category: total found and the nearest few, with straight-line `distance_km`                                      |
| `find_amenities_in_area(local_level_code, per_category=3, near_lat, near_lon)` | `POST /amenities/area` | counts for a whole municipality by category and type, plus examples                                                  |
| `search_routes(query, limit=5)`                                                | `GET /routes`          | trek routes: name, ref, length, `num_parts`, `continuous`, `relation_id`                                             |
| `get_route_details(relation_id)`                                               | `GET /routes/{id}`     | start/end points, area, description, OSM link, map reference (no line geometry)                                      |

Typical chain for "hospitals near Chhatradev?":
`resolve_place` → `find_amenities_nearby`, or `resolve_place` → `get_place_profile` → `find_amenities_in_area` for the whole municipality.

Latitude/longitude parameters are limited to Nepal's range (lat 26.3–30.5, lon 80.0–88.3).

---

## 3. Endpoints

| Path      | Protocol                                | Purpose                                                                                                          |
| --------- | --------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `/mcp`    | MCP over **Streamable HTTP** (JSON-RPC) | the MCP endpoint clients connect to (needs an API key when keys are configured)                                  |
| `/health` | plain HTTP `GET`                        | `{"status": "ok", ...}` while the server runs (Docker health check). Never needs a key. Does not check geo-data. |

---

## 4. Configuration & security

| Variable                                                        | Default                 | Meaning                                                                                           |
| --------------------------------------------------------------- | ----------------------- | ------------------------------------------------------------------------------------------------- |
| `GEO_DATA_URL`                                                  | `http://127.0.0.1:8001` | where geo-data runs. In Docker: `http://nepal-geo-data:8001`                                      |
| `GEO_DATA_TIMEOUT_S`                                            | `15`                    | seconds to wait for geo-data                                                                      |
| `MCP_HOST`                                                      | `127.0.0.1`             | listen address. Docker: `0.0.0.0`                                                                 |
| `MCP_PORT`                                                      | `8004`                  | listen port                                                                                       |
| `MCP_PATH`                                                      | `/mcp`                  | MCP endpoint path                                                                                 |
| `LOG_LEVEL`                                                     | `INFO`                  | logging level                                                                                     |
| `GEO_MCP_API_KEYS` (or `MCP_API_KEYS`)                          | empty                   | API key **hashes**, `name:sha256hex,...`. Empty = **no authentication** (local development only). |
| `MCP_RATE_LIMIT_PER_MIN` (`.env`: `GEO_MCP_RATE_LIMIT_PER_MIN`) | `60`                    | tool calls per client per minute; `0` = off                                                       |

### API keys

1. Create one key **per client** (from `services/geo-mcp`):
   ```powershell
   .\mcpenv\Scripts\python.exe scripts\new_api_key.py disaster-assistant
   ```
   It prints the key (shown **once**: give it only to that client, privately) and a `name:hash` entry.
2. Add the entry to `GEO_MCP_API_KEYS` in the project `.env` (comma-separated for several clients) and restart geo-mcp (`docker compose up -d geo-mcp`).
3. The client sends `Authorization: Bearer <key>` with every request, over HTTPS whenever it leaves your machine. With the MCP SDK: `Client(url, auth=BearerAuth(key))` from `mcp.client.oauth` (it refuses plain `http://` to non-local addresses unless `allow_insecure_http=True`).
4. To revoke a client, delete its entry and restart.

How it works (`app/security.py`):

- **`ApiKeyMiddleware`** (HTTP level, before any MCP message is read): no/unknown key → `401` with `WWW-Authenticate: Bearer`. Keys are compared as SHA-256 hashes with a constant-time comparison; only the client's **name** is passed on and logged.
- **`RateLimiter`** (MCP level, SDK middleware): counts only `tools/call`, per client, in a sliding 60-second window; above the limit the call fails with JSON-RPC error `-32029` and a "try again in N seconds" message.

> [!NOTE]
> API keys suit known clients (your assistants, trusted testers, MCP Inspector, which can send a bearer token). A public connector for many users (e.g. a custom connector in Claude) is normally secured with **OAuth** instead; the SDK supports that via `token_verifier` + `AuthSettings`, which need an authorization server.

> [!NOTE]
> With `MCP_HOST=127.0.0.1` the SDK enables DNS-rebinding protection: only requests addressed to `localhost`/`127.0.0.1` are accepted (others get HTTP 421). With `0.0.0.0` (Docker) it is off, so other containers can use `http://nepal-geo-mcp:8004/mcp`. Before exposing geo-mcp publicly, set allowed hosts explicitly and put it behind the gateway with HTTPS.

---

## 5. Running

### Local (development)

geo-data must be running (`docker compose up -d geo-data`). From `services/geo-mcp`:

```powershell
python -m venv mcpenv
.\mcpenv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\mcpenv\Scripts\python.exe -m app.server
```

The server listens on `http://127.0.0.1:8004/mcp`.

### Docker Compose

From the project root:

```powershell
docker compose up -d --build geo-mcp
docker compose ps          # nepal-geo-mcp should become "healthy"
```

Starts geo-data (and PostGIS) first if needed. Port 8004 is published on localhost only.

---

## 6. Testing

### Automated tests

```powershell
cd services/geo-mcp
.\mcpenv\Scripts\python.exe -m pytest -v
```

43 tests, fully offline (about 1 second):

- A real MCP client (`mcp.Client`) connects to the server **in-process**, so tool listing, argument validation and error results go through the actual protocol.
- geo-data is replaced by fakes (`unittest.mock.AsyncMock`); `geo_client` is tested with `httpx.MockTransport` (a fake network).
- API keys are tested with real HTTP requests through Starlette's `TestClient` (`tests/test_security.py`).

### By hand: MCP Inspector

```powershell
npx @modelcontextprotocol/inspector
```

In the browser: add a server with transport **Streamable HTTP** and URL `http://127.0.0.1:8004/mcp` (when keys are on, add the key as a bearer token / `Authorization` header in the server's settings), connect, open **Tools**. The right panel shows every JSON-RPC message (Protocol) and HTTP request (Network).

---

## 7. Code layout

```
services/geo-mcp/
├── app/
│   ├── server.py        MCP server: the six tools, /health, startup (build_app)
│   ├── geo_client.py    the only code that calls geo-data (GeoDataError with status_code)
│   ├── security.py      API key middleware + rate limiter
│   └── config.py        settings from environment variables
├── scripts/
│   └── new_api_key.py   create a key for one client (prints key + name:hash)
├── tests/
│   ├── conftest.py      fresh rate limiter for every test
│   ├── test_geo_mcp.py  tools, errors, geo_client
│   └── test_security.py API keys and rate limiting
├── Dockerfile
├── requirements.txt     mcp 2.4.0, httpx, python-dotenv (pinned)
├── requirements-dev.txt + pytest, pytest-asyncio
└── pytest.ini
```

> [!NOTE]
> Built with the **MCP Python SDK 2.x**: the server class is `MCPServer` from `mcp.server.mcpserver`. Most online tutorials use SDK 1.x (`from mcp.server.fastmcp import FastMCP`) and need adapting.

---

## 8. Next steps

- Assistants connect as MCP clients (`mcp.Client("http://nepal-geo-mcp:8004/mcp")`).
- Expose `/mcp` through the API gateway (HTTPS, gateway-level limits); OAuth if it becomes a public connector.
- Optional: output schemas for tool results; resources (e.g. data freshness).
