"""Tests for FootballDataClient, TokenBucketRateLimiter, and SQLite TTL cache."""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.clients.footballdata import (
    FootballDataClient,
    FootballDataPlanError,
    FootballDataRateLimitError,
    TokenBucketRateLimiter,
)
from app.db.models import ApiCacheModel


@pytest.mark.asyncio
async def test_token_bucket_limiter_enforces_rate():
    """Prove that 6 calls succeed immediately and the 7th call waits for refill."""
    fake_time = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return fake_time[0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        fake_time[0] += seconds

    limiter = TokenBucketRateLimiter(rate_per_minute=6, clock=clock, sleep_fn=fake_sleep)

    # First 6 acquisitions should not sleep
    for _ in range(6):
        waited = await limiter.acquire()
        assert waited == 0.0
    assert len(sleeps) == 0

    # 7th acquisition must wait ~10s (60s / 6 tokens)
    waited_7th = await limiter.acquire()
    assert waited_7th == pytest.approx(10.0, rel=1e-3)
    assert len(sleeps) == 1


@pytest.mark.asyncio
async def test_footballdata_client_methods_and_cache(test_session):
    """Test team_matches, standings, match, and SQLite TTL cache hits."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        assert request.headers.get("X-Auth-Token") == "test_key"

        if request.url.path == "/v4/teams/86/matches":
            return httpx.Response(
                200,
                json={"matches": [{"id": 1001, "status": "FINISHED"}]},
            )
        if request.url.path == "/v4/competitions/PD/standings":
            return httpx.Response(
                200,
                json={"standings": [{"type": "TOTAL", "table": []}]},
            )
        if request.url.path == "/v4/matches/1001":
            return httpx.Response(200, json={"id": 1001, "status": "FINISHED"})
        if request.url.path == "/v4/competitions/CDR/matches":
            return httpx.Response(403, text="Not available in your plan")
        if request.url.path == "/v4/competitions/PL/matches":
            return httpx.Response(429, text="Too Many Requests")
        return httpx.Response(404)

    @asynccontextmanager
    async def mock_session_factory():
        yield test_session

    transport = httpx.MockTransport(handler)
    limiter = TokenBucketRateLimiter(rate_per_minute=60)
    client = FootballDataClient(
        api_key="test_key",
        transport=transport,
        limiter=limiter,
        use_cache=True,
        session_factory=mock_session_factory,
    )

    # First call hits network
    res1 = await client.team_matches(86)
    assert res1["matches"][0]["id"] == 1001
    assert call_count == 1

    # Second identical call hits SQLite cache (call_count stays 1)
    res2 = await client.team_matches(86)
    assert res2["matches"][0]["id"] == 1001
    assert call_count == 1

    # Standings & match
    st = await client.standings("PD")
    assert st["standings"][0]["type"] == "TOTAL"
    m = await client.match(1001)
    assert m["id"] == 1001
    assert call_count == 3

    # 403 Plan error
    with pytest.raises(FootballDataPlanError):
        await client.competition_matches("CDR")

    # 429 Rate limit error
    with pytest.raises(FootballDataRateLimitError):
        await client.competition_matches("PL")


@pytest.mark.asyncio
async def test_cache_expiration_triggers_refetch(test_session):
    """Expired cache entries must trigger a fresh API request."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(200, json={"id": 86, "name": "Real Madrid CF", "call": call_count})

    @asynccontextmanager
    async def mock_session_factory():
        yield test_session

    # Seed expired cache row
    expired_entry = ApiCacheModel(
        cache_key='fd:/teams/86:{}',
        response_json=json.dumps({"id": 86, "name": "Stale"}),
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    test_session.add(expired_entry)
    await test_session.commit()

    client = FootballDataClient(
        api_key="test_key",
        transport=httpx.MockTransport(handler),
        limiter=TokenBucketRateLimiter(rate_per_minute=60),
        use_cache=True,
        session_factory=mock_session_factory,
    )

    data = await client.team(86)
    assert data["name"] == "Real Madrid CF"
    assert call_count == 1
