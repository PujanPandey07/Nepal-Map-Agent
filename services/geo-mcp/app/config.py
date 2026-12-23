# services/geo-mcp/app/config.py
"""
Central configuration for geo-mcp.

All settings come from environment variables (or the .env file next to
docker-compose.yml, loaded once at startup).  Nothing is hard-coded elsewhere.
Same pattern as services/geo-data/app/config.py.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# Walk up from this file to find the project-root .env, then the service-level
# .env (if it exists), giving the service-level file higher priority.
_parents = Path(__file__).resolve().parents
if len(_parents) > 3:
    # nepal-map-agent/   (app -> geo-mcp -> services -> root)
    _project_root = _parents[3]
    _service_root = _parents[1]  # services/geo-mcp/
    # project root .env (lower priority)
    load_dotenv(_project_root / ".env")
    # service .env (higher priority)
    load_dotenv(_service_root / ".env", override=True)
elif len(_parents) > 1:
    load_dotenv(_parents[1] / ".env")


# ── geo-data (the REST API this server wraps) ────────────────────────────────

# Where geo-data runs.  Outside Docker: http://127.0.0.1:8001
# Inside Docker (later):               http://nepal-geo-data:8001
GEO_DATA_URL: str = os.getenv(
    "GEO_DATA_URL", "http://127.0.0.1:8001").rstrip("/")

# How long to wait for geo-data before giving up, in seconds.
# /resolve can fall back to Nominatim (1 request/s), so allow some slack.
GEO_DATA_TIMEOUT_S: float = float(os.getenv("GEO_DATA_TIMEOUT_S", "15"))


# ── MCP server ───────────────────────────────────────────────────────────────

# Address the MCP server listens on.
#   127.0.0.1 = only this computer can connect (local development)
#   0.0.0.0   = any network interface (needed inside a Docker container)
MCP_HOST: str = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT: int = int(os.getenv("MCP_PORT", "8004"))

# The URL path of the MCP endpoint: clients connect to http://<host>:<port>/mcp
MCP_PATH: str = os.getenv("MCP_PATH", "/mcp")

LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").upper()


# ── Security ─────────────────────────────────────────────────────────────────

# Allowed API keys, stored as HASHES (never the keys themselves), one entry per
# client:   name:sha256hex,name2:sha256hex
# Create one with:  python scripts/new_api_key.py <client-name>
# Empty = authentication OFF (local development, MCP Inspector without a key).
# (In the project .env it is called GEO_MCP_API_KEYS, since that file is shared
#  by all services; docker-compose passes it to the container.)
MCP_API_KEYS: str = os.getenv(
    "MCP_API_KEYS") or os.getenv("GEO_MCP_API_KEYS", "")

# Maximum tool calls per client per minute.  0 = no limit.
MCP_RATE_LIMIT_PER_MIN: int = int(os.getenv("MCP_RATE_LIMIT_PER_MIN", "60"))
