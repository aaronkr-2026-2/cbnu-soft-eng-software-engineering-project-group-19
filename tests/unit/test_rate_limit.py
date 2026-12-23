from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request

from app.core import rate_limit


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(rate_limit, "_attempts", {})
    monkeypatch.setattr(rate_limit, "_windows", {}, raising=False)
    monkeypatch.setattr(rate_limit, "_checks", 0)
    return clock


def test_rate_limit_reports_retry_time_and_allows_requests_after_window(clock):
    request = Request({"type": "http", "client": ("192.0.2.1", 1234)})

    rate_limit.enforce_rate_limit(request, scope="login", max_attempts=1, window_seconds=10)
    clock.now += 2.5
    with pytest.raises(HTTPException) as rejected:
        rate_limit.enforce_rate_limit(request, scope="login", max_attempts=1, window_seconds=10)

    assert rejected.value.status_code == 429
    assert rejected.value.headers == {"Retry-After": "8"}

    clock.now += 7.5
    rate_limit.enforce_rate_limit(request, scope="login", max_attempts=1, window_seconds=10)


def test_rate_limit_tracks_ips_and_scopes_independently(clock):
    first_client = Request({"type": "http", "client": ("192.0.2.1", 1234)})
    other_client = Request({"type": "http", "client": ("192.0.2.2", 1234)})

    rate_limit.enforce_rate_limit(first_client, scope="login", max_attempts=1, window_seconds=10)
    rate_limit.enforce_rate_limit(first_client, scope="reset", max_attempts=1, window_seconds=10)
    rate_limit.enforce_rate_limit(other_client, scope="login", max_attempts=1, window_seconds=10)

    with pytest.raises(HTTPException) as rejected:
        rate_limit.enforce_rate_limit(
            first_client, scope="login", max_attempts=1, window_seconds=10
        )

    assert rejected.value.status_code == 429


def test_cleanup_uses_each_scope_window_instead_of_current_request_window(clock):
    long_window_client = Request({"type": "http", "client": ("192.0.2.10", 1234)})
    rate_limit.enforce_rate_limit(
        long_window_client, scope="long", max_attempts=1, window_seconds=1_000
    )

    # Move past the short window but remain inside the long window.
    clock.now += 20
    for index in range(254):
        client = Request({"type": "http", "client": (f"198.51.100.{index + 1}", 1234)})
        rate_limit.enforce_rate_limit(
            client, scope="short", max_attempts=2, window_seconds=10
        )

    # The next accepted request triggers periodic cleanup. The long-window
    # bucket must survive even though it is older than the short cutoff.
    cleanup_client = Request({"type": "http", "client": ("203.0.113.1", 1234)})
    rate_limit.enforce_rate_limit(
        cleanup_client, scope="short", max_attempts=2, window_seconds=10
    )

    with pytest.raises(HTTPException) as rejected:
        rate_limit.enforce_rate_limit(
            long_window_client, scope="long", max_attempts=1, window_seconds=1_000
        )

    assert rejected.value.status_code == 429
