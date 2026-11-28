"""football-data.org v4 API client with token-bucket rate limiting and SQLite TTL cache."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

import httpx
from sqlalchemy import select
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.db.models import ApiCacheModel
from app.db.session import get_session
from app.logging_conf import get_logger

logger = get_logger("madridista.clients.footballdata")

BASE_URL = "https://api.football-data.org/v4"


class FootballDataError(Exception):
    """Base error for football-data.org client."""


class FootballDataPlanError(FootballDataError):
    """Raised when endpoint/competition is not included in the current API plan (403)."""


class FootballDataRateLimitError(FootballDataError):
    """Raised when rate limit (429) is hit."""


class FootballDataTransientError(FootballDataError):
    """Raised for transient 5xx or network errors eligible for retry."""


class TokenBucketRateLimiter:
    """Async token-bucket rate limiter enforcing max `rate_per_minute` requests."""

    def __init__(
        self,
        rate_per_minute: int = 6,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be positive")
        self.capacity = float(rate_per_minute)
        self.tokens = float(rate_per_minute)
        self.refill_rate = float(rate_per_minute) / 60.0  # tokens per second
        self._clock = clock
        self._sleep = sleep_fn
        self._last_refill = self._clock()
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """Acquire one token, sleeping if bucket is empty. Returns seconds waited."""
        waited = 0.0
        async with self._lock:
            while True:
                now = self._clock()
                elapsed = max(0.0, now - self._last_refill)
                if elapsed > 0:
                    self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate)
                    self._last_refill = now

                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return waited

                needed = 1.0 - self.tokens
                wait_seconds = needed / self.refill_rate
                logger.debug("TokenBucketRateLimiter waiting", wait_seconds=round(wait_seconds, 2))
                await self._sleep(wait_seconds)
                waited += wait_seconds


class FootballDataClient:
    """Typed, rate-limited, cached async client for football-data.org v4."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        max_req_per_min: Optional[int] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        limiter: Optional[TokenBucketRateLimiter] = None,
        use_cache: bool = True,
        session_factory: Any = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else settings.football_data_api_key
        rate = max_req_per_min or settings.limits.football_data_max_req_per_min
        self.limiter = limiter or TokenBucketRateLimiter(rate_per_minute=rate)
        self._transport = transport
        self.use_cache = use_cache
        self._session_factory = session_factory or get_session

    def _build_client(self) -> httpx.AsyncClient:
        headers = {"X-Auth-Token": self.api_key} if self.api_key else {}
        return httpx.AsyncClient(
            base_url=BASE_URL,
            headers=headers,
            timeout=15.0,
            transport=self._transport,
        )

    async def _get_cached(self, cache_key: str) -> Optional[dict[str, Any]]:
        if not self.use_cache:
            return None
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            result = await session.execute(
                select(ApiCacheModel).where(ApiCacheModel.cache_key == cache_key)
            )
            entry = result.scalar_one_or_none()
            if entry is not None:
                expires = entry.expires_at
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires > now:
                    logger.debug("Cache hit", cache_key=cache_key)
                    return json.loads(entry.response_json)
        return None

    async def _set_cached(
        self, cache_key: str, data: dict[str, Any], ttl_seconds: int
    ) -> None:
        if not self.use_cache or ttl_seconds <= 0:
            return
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        payload = json.dumps(data)
        async with self._session_factory() as session:
            result = await session.execute(
                select(ApiCacheModel).where(ApiCacheModel.cache_key == cache_key)
            )
            entry = result.scalar_one_or_none()
            if entry is None:
                entry = ApiCacheModel(
                    cache_key=cache_key,
                    response_json=payload,
                    status_code=200,
                    expires_at=expires_at,
                )
                session.add(entry)
            else:
                entry.response_json = payload
                entry.expires_at = expires_at
                entry.created_at = now
            await session.commit()

    @retry(
        retry=retry_if_exception_type(FootballDataTransientError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    async def _request(
        self,
        path: str,
        params: Optional[dict[str, Any]] = None,
        ttl_seconds: int = 300,
    ) -> dict[str, Any]:
        params_clean = {k: v for k, v in (params or {}).items() if v is not None}
        cache_key = f"fd:{path}:{json.dumps(params_clean, sort_keys=True)}"

        cached = await self._get_cached(cache_key)
        if cached is not None:
            return cached

        await self.limiter.acquire()

        async with self._build_client() as client:
            try:
                resp = await client.get(path, params=params_clean)
            except httpx.HTTPError as exc:
                logger.warning("football-data HTTP error", path=path, error=str(exc))
                raise FootballDataTransientError(str(exc)) from exc

        if resp.status_code == 200:
            data = resp.json()
            await self._set_cached(cache_key, data, ttl_seconds=ttl_seconds)
            return data

        if resp.status_code == 403:
            body_text = resp.text[:200]
            logger.warning(
                "football-data 403 Forbidden (resource not in plan)",
                path=path,
                body=body_text,
            )
            raise FootballDataPlanError(f"Resource not in current plan ({path}): {body_text}")

        if resp.status_code == 429:
            logger.warning("football-data 429 Rate Limit hit", path=path)
            raise FootballDataRateLimitError(f"Rate limit exceeded on {path}")

        if resp.status_code >= 500:
            logger.warning("football-data 5xx server error", path=path, status=resp.status_code)
            raise FootballDataTransientError(f"Server error {resp.status_code} on {path}")

        raise FootballDataError(f"Unexpected status {resp.status_code} on {path}: {resp.text[:200]}")

    async def team(self, team_id: int, ttl_seconds: int = 86400) -> dict[str, Any]:
        """Fetch team metadata (used to verify Real Madrid ID = 86)."""
        return await self._request(f"/teams/{team_id}", ttl_seconds=ttl_seconds)

    async def team_matches(
        self,
        team_id: int,
        status: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 20,
        ttl_seconds: int = 900,
    ) -> dict[str, Any]:
        """Fetch matches for a team."""
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        if date_from:
            params["dateFrom"] = date_from
        if date_to:
            params["dateTo"] = date_to
        return await self._request(f"/teams/{team_id}/matches", params=params, ttl_seconds=ttl_seconds)

    async def competition_matches(
        self,
        competition_code: str,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        status: Optional[str] = None,
        ttl_seconds: int = 900,
    ) -> dict[str, Any]:
        """Fetch matches for a competition within an optional date range."""
        params: dict[str, Any] = {}
        if date_from:
            params["dateFrom"] = date_from
        if date_to:
            params["dateTo"] = date_to
        if status:
            params["status"] = status
        return await self._request(
            f"/competitions/{competition_code}/matches", params=params, ttl_seconds=ttl_seconds
        )

    async def standings(self, competition_code: str, ttl_seconds: int = 3600) -> dict[str, Any]:
        """Fetch league standings for a competition."""
        return await self._request(
            f"/competitions/{competition_code}/standings", ttl_seconds=ttl_seconds
        )

    async def match(self, match_id: int, ttl_seconds: int = 120) -> dict[str, Any]:
        """Fetch single match details."""
        return await self._request(f"/matches/{match_id}", ttl_seconds=ttl_seconds)
