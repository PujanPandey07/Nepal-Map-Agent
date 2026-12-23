# services/geo-mcp/app/security.py
"""
Security for geo-mcp: API keys and rate limiting.

Two layers, at two different levels:

  1. ApiKeyMiddleware (HTTP level)
     Runs before any MCP message is read.  Requests to the MCP endpoint must
     carry "Authorization: Bearer <key>" with a known key, otherwise HTTP 401.
     /health stays open (Docker's health check has no key).

  2. RateLimiter (MCP level)
     Counts only "tools/call" messages, per client, in a sliding one-minute
     window.  The handshake and tool listing are not counted.

Keys are stored as SHA-256 hashes: the server can check a key, but someone who
reads the server's settings cannot use them.  (A fast hash is fine here because
the keys are long random strings that cannot be guessed; human passwords would
need a slow hash such as bcrypt.)
"""
import hashlib
import hmac
import json
import logging
import time
from collections import defaultdict, deque
from typing import Any

from mcp.shared.exceptions import MCPError

logger = logging.getLogger("geo-mcp.security")


# ── API keys ──────────────────────────────────────────────────────────────────

def hash_key(key: str) -> str:
    """SHA-256 fingerprint of a key, as 64 hex characters."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def parse_key_hashes(setting: str) -> dict[str, str]:
    """
    Turn "name:hash,name2:hash2" into {hash: name}.
    Raises ValueError for a malformed entry, so a typo stops the server at
    startup instead of silently locking everyone out.
    """
    keys: dict[str, str] = {}
    for entry in setting.split(","):
        entry = entry.strip()
        if not entry:
            continue
        name, sep, digest = entry.partition(":")
        name, digest = name.strip(), digest.strip().lower()
        if not sep or not name or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(
                f"MCP_API_KEYS entry must be name:<64 hex characters>, got {entry[:20]!r}...")
        keys[digest] = name
    return keys


class ApiKeyMiddleware:
    """
    ASGI middleware: checks the API key on requests to protected_path.

    On success it stores the client's NAME (never the key) in the request
    state, where the rate limiter and logs can read it.
    """

    def __init__(self, app, key_hashes: dict[str, str], protected_path: str):
        self.app = app
        self.key_hashes = key_hashes
        self.protected_path = protected_path.rstrip("/")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self._is_protected(scope["path"]):
            await self.app(scope, receive, send)
            return

        client_name = self._check(scope)
        if client_name is None:
            await self._unauthorized(send)
            return

        scope.setdefault("state", {})["client_name"] = client_name
        await self.app(scope, receive, send)

    def _is_protected(self, path: str) -> bool:
        path = path.rstrip("/")
        return path == self.protected_path or path.startswith(self.protected_path + "/")

    def _check(self, scope) -> str | None:
        """Return the client's name for a valid key, else None."""
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        scheme, _, key = auth.partition(" ")
        if scheme.lower() != "bearer" or not key.strip():
            logger.warning("Rejected request without a bearer token")
            return None

        given = hash_key(key.strip())
        for stored, name in self.key_hashes.items():
            # compare_digest takes the same time whether the first character or
            # the last one differs, so response times reveal nothing about a key.
            if hmac.compare_digest(given, stored):
                return name
        logger.warning("Rejected request with an unknown API key")
        return None

    @staticmethod
    async def _unauthorized(send):
        body = json.dumps(
            {"error": "unauthorized", "detail": "A valid API key is required."}).encode()
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"www-authenticate", b'Bearer realm="geo-mcp"'),
            ],
        })
        await send({"type": "http.response.body", "body": body})


# ── Rate limiting ─────────────────────────────────────────────────────────────

# JSON-RPC error code for "rate limit exceeded".  Codes -32000 to -32099 are
# reserved for server-defined errors.
RATE_LIMIT_ERROR_CODE = -32029


class RateLimiter:
    """
    MCP middleware: at most `per_minute` tool calls per client in any
    60-second window (a "sliding window").  per_minute = 0 turns it off.
    """

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.calls: dict[str, deque[float]] = defaultdict(
            deque)   # client -> call times

    @staticmethod
    def _client_name(ctx: Any) -> str:
        """The name ApiKeyMiddleware stored, or 'anonymous' when auth is off."""
        request = getattr(ctx, "request", None)
        state = getattr(request, "state", None)
        return getattr(state, "client_name", None) or "anonymous"

    async def __call__(self, ctx: Any, call_next):
        if self.per_minute <= 0 or ctx.method != "tools/call":
            return await call_next(ctx)

        client = self._client_name(ctx)
        now = time.monotonic()
        window = self.calls[client]
        # forget calls older than a minute
        while window and now - window[0] >= 60:
            window.popleft()

        if len(window) >= self.per_minute:
            retry_after = int(60 - (now - window[0])) + 1
            logger.warning("Rate limit hit for client %r", client)
            raise MCPError(
                RATE_LIMIT_ERROR_CODE,
                f"Rate limit exceeded: at most {self.per_minute} tool calls per minute. "
                f"Try again in {retry_after} seconds.",
            )

        window.append(now)
        logger.info("tools/call by %s", client)
        return await call_next(ctx)
