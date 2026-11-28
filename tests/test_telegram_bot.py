"""Tests for Telegram control room commands, owner-only guard, and i18n."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from sqlalchemy import select
from telegram.ext import ApplicationHandlerStop

from app.db.models import FactsNoteModel, SettingsModel
from app.telegram_bot.bot import owner_only_guard
from app.telegram_bot.handlers.commands import (
    cmd_facts,
    cmd_idea,
    cmd_kill,
    cmd_lang,
    cmd_pause,
    cmd_resume,
    cmd_status,
)
from app.telegram_bot.i18n import t


def _make_update(chat_id: int, text: str = "") -> MagicMock:
    update = MagicMock()
    update.effective_chat.id = chat_id
    update.effective_user.id = chat_id
    update.effective_user.username = "tester"
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_context(args: list[str] | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.user_data = {}
    ctx.args = args or []
    return ctx


def test_i18n_translations():
    """Verify Somali default and English translations load properly."""
    so_msg = t("welcome", "so")
    en_msg = t("welcome", "en")
    assert "Madridista AI" in so_msg
    assert "Madridista AI" in en_msg
    assert so_msg != en_msg


@pytest.mark.asyncio
async def test_owner_only_guard_blocks_stranger(monkeypatch):
    """Strangers must be blocked with ApplicationHandlerStop."""
    from app import config
    monkeypatch.setattr(config.settings, "owner_chat_id", 111222333)

    stranger_update = _make_update(chat_id=999888777)
    ctx = _make_context()

    with pytest.raises(ApplicationHandlerStop):
        await owner_only_guard(stranger_update, ctx)


@pytest.mark.asyncio
async def test_owner_only_guard_allows_owner(monkeypatch):
    """Owner chat_id must pass without raising."""
    from app import config
    monkeypatch.setattr(config.settings, "owner_chat_id", 111222333)

    owner_update = _make_update(chat_id=111222333)
    ctx = _make_context()

    await owner_only_guard(owner_update, ctx)


@pytest.mark.asyncio
async def test_kill_pause_resume_persists(test_session, monkeypatch):
    """Verify /kill, /pause, /resume persist in database."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)

    update = _make_update(chat_id=123456789)
    ctx = _make_context()

    # /pause
    await cmd_pause(update, ctx)
    res = await test_session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    row = res.scalar_one()
    assert row.paused is True
    assert row.killed is False

    # /kill
    await cmd_kill(update, ctx)
    res = await test_session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    row = res.scalar_one()
    assert row.killed is True
    assert row.paused is True

    # /status reports killed
    await cmd_status(update, ctx)
    status_call_text = update.message.reply_text.call_args[0][0]
    assert "Kill Switch" in status_call_text

    # /resume
    await cmd_resume(update, ctx)
    res = await test_session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    row = res.scalar_one()
    assert row.killed is False
    assert row.paused is False


@pytest.mark.asyncio
async def test_idea_and_facts_commands(test_session, monkeypatch):
    """Verify /idea and /facts store notes in database."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)

    update = _make_update(chat_id=123456789)

    await cmd_idea(update, _make_context(args=["Vinicius", "is", "on", "fire"]))
    await cmd_facts(update, _make_context(args=["Bellingham", "scored", "2", "goals"]))

    res = await test_session.execute(select(FactsNoteModel).order_by(FactsNoteModel.id))
    notes = res.scalars().all()
    assert len(notes) == 2
    assert notes[0].note_text == "[IDEA] Vinicius is on fire"
    assert notes[1].note_text == "Bellingham scored 2 goals"


@pytest.mark.asyncio
async def test_lang_command(test_session, monkeypatch):
    """Verify /lang switches locale in user_data and DB."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)

    update = _make_update(chat_id=123456789)
    ctx = _make_context(args=["en"])
    await cmd_lang(update, ctx)

    assert ctx.user_data["locale"] == "en"
    res = await test_session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    assert res.scalar_one().locale == "en"
