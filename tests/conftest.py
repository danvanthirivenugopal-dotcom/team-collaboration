"""Pytest configuration: reset in-memory rate-limit buckets cleanly per test."""
import pytest
from backend.security.rate_limit import rate_limiter


@pytest.fixture(autouse=True)
def _reset_rate_limiter_per_test():
    with rate_limiter._lock:
        rate_limiter._hits.clear()
    yield
    with rate_limiter._lock:
        rate_limiter._hits.clear()
