# services/geo-mcp/tests/conftest.py
"""Shared test setup: give every test a fresh rate limiter."""
import pytest

from app.server import rate_limiter


@pytest.fixture(autouse=True)
def fresh_rate_limiter():
    """Forget earlier tool calls, so tests never hit the limit by accident."""
    saved = rate_limiter.per_minute
    rate_limiter.calls.clear()
    yield
    rate_limiter.calls.clear()
    rate_limiter.per_minute = saved
