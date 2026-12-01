"""Unit tests for Madridista AI Telegram Mini App / Dashboard backend."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.dashboard.server import dashboard_app
from app.db.models import SettingsModel


@pytest.mark.asyncio
async def test_dashboard_health_endpoint():
    """Verify /health returns 200 OK for Render healthcheck & keep-alive pings."""
    async with AsyncClient(
        transport=ASGITransport(app=dashboard_app), base_url="http://test"
    ) as ac:
        response = await ac.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "madridista-ai"}


@pytest.mark.asyncio
async def test_dashboard_html_serves_ok():
    """Verify the Mini App root route serves valid HTML with Telegram WebApp SDK."""
    async with AsyncClient(
        transport=ASGITransport(app=dashboard_app), base_url="http://test"
    ) as ac:
        response = await ac.get("/")
    assert response.status_code == 200
    assert "MADRIDISTA AI" in response.text
    assert "telegram-web-app.js" in response.text
    assert "tailwind" in response.text


@pytest.mark.asyncio
async def test_dashboard_api_stats(test_session, monkeypatch):
    """Verify /api/stats returns complete metrics and Facebook insights."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.dashboard.server.get_session", mock_get_session)
    monkeypatch.setattr("app.config.settings.dry_run", True)

    async with AsyncClient(
        transport=ASGITransport(app=dashboard_app), base_url="http://test"
    ) as ac:
        response = await ac.get("/api/stats")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "online"
    assert "page" in data
    assert "metrics" in data
    assert "system" in data
    assert "recent_posts" in data
    assert data["system"]["creator"] == "Hamze Zinson (@hamzezinson1)"


@pytest.mark.asyncio
async def test_dashboard_toggle_pause(test_session, monkeypatch):
    """Verify /api/action/toggle_pause toggles system pause flag."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.dashboard.server.get_session", mock_get_session)

    async with AsyncClient(
        transport=ASGITransport(app=dashboard_app), base_url="http://test"
    ) as ac:
        res1 = await ac.post("/api/action/toggle_pause")
        assert res1.status_code == 200
        p1 = res1.json()["paused"]

        res2 = await ac.post("/api/action/toggle_pause")
        assert res2.status_code == 200
        p2 = res2.json()["paused"]

        assert p1 != p2
