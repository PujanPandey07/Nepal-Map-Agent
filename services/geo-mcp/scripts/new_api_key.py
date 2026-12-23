# services/geo-mcp/scripts/new_api_key.py
"""
Create a new API key for one client of geo-mcp.

Usage (from services/geo-mcp):
    .\\mcpenv\\Scripts\\python.exe scripts\\new_api_key.py disaster-assistant

Prints:
  - the KEY: give it to that client only, through a private channel.
    It is shown once; the server never stores it.
  - the line to add to MCP_API_KEYS (in the project's .env): name:hash
"""
import re
import secrets
import sys
from pathlib import Path

# so "app" can be imported
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.security import hash_key  # noqa: E402

if len(sys.argv) != 2 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", sys.argv[1]):
    sys.exit("Usage: new_api_key.py <client-name>   (letters, digits, - _ . ; max 40)")

name = sys.argv[1]
key = "geomcp_" + secrets.token_urlsafe(32)

print()
print(f"New API key for '{name}' (shown ONCE, give it only to this client):")
print()
print(f"    {key}")
print()
print("Add this entry to GEO_MCP_API_KEYS in the project's .env")
print("(comma-separated if there are already entries), then restart geo-mcp:")
print()
print(f"    {name}:{hash_key(key)}")
print()
