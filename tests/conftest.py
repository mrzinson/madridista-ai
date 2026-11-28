"""Pytest fixtures and environment configuration."""

import asyncio
from typing import AsyncGenerator
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.db.base import Base
from app.db.models import SettingsModel


@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for each test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def test_settings(tmp_path) -> Settings:
    """Return an isolated Settings instance using a temp directory."""
    db_path = tmp_path / "test_madridista.db"
    return Settings(
        DRY_RUN=True,
        APP_ENV="testing",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path}",
        DATA_DIR=tmp_path / "data",
        MEDIA_DIR=tmp_path / "media",
        TELEGRAM_BOT_TOKEN="mock_bot_token_123456",
        OWNER_CHAT_ID=123456789,
        GEMINI_API_KEY="mock_gemini_key",
        FOOTBALL_DATA_API_KEY="mock_fd_token",
        FB_PAGE_ID="1234567890",
        FB_PAGE_ACCESS_TOKEN="mock_fb_page_token",
    )


@pytest.fixture
async def test_session(test_settings) -> AsyncGenerator[AsyncSession, None]:
    """Provide an in-memory or isolated file SQLite async session."""
    engine = create_async_engine(test_settings.database_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with session_maker() as session:
        # Seed default settings record
        initial_settings = SettingsModel(
            id=1,
            paused=False,
            killed=False,
            owner_timezone=test_settings.schedule.owner_timezone,
            locale=test_settings.default_locale,
        )
        session.add(initial_settings)
        await session.commit()
        yield session

    await engine.dispose()
