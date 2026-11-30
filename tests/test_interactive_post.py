"""Tests for interactive /post choice (with image vs text-only) and post_now loading indicator."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.db.models import DraftModel
from app.telegram_bot.handlers.approval import cb_post_now
from app.telegram_bot.handlers.commands import cb_generate_choice, cmd_post


def _make_callback_update(data: str) -> MagicMock:
    update = MagicMock()
    update.callback_query = MagicMock()
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_reply_markup = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    update.callback_query.message = MagicMock()
    update.callback_query.message.reply_text = AsyncMock(return_value=MagicMock(delete=AsyncMock()))
    update.callback_query.message.delete = AsyncMock()
    return update


@pytest.mark.asyncio
async def test_cmd_post_shows_interactive_choice():
    """Verify /post displays inline keyboard with image choice."""
    update = MagicMock()
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.user_data = {}
    ctx.args = ["El", "Clásico", "hype"]

    await cmd_post(update, ctx)

    assert update.message.reply_text.called
    call_args = update.message.reply_text.call_args
    prompt_sent = call_args[0][0] if call_args[0] else call_args.kwargs.get("text", "")
    assert "📸" in prompt_sent or "Sawir" in prompt_sent
    assert call_args.kwargs.get("reply_markup") is not None
    assert ctx.user_data["pending_post_idea"] == "El Clásico hype"


@pytest.mark.asyncio
async def test_cb_generate_choice_with_image(test_session, monkeypatch, tmp_path):
    """Verify choosing 'with_image' generates a meme card and attaches to draft."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.services.image_branding.OUTPUT_MEDIA_DIR", tmp_path)

    update = _make_callback_update("gen_choice|with_image")
    ctx = MagicMock()
    ctx.user_data = {"pending_post_idea": "Mbappé masterclass"}
    ctx.application = MagicMock()
    ctx.application.bot.send_message = AsyncMock(return_value=MagicMock(message_id=555))
    ctx.application.bot.send_photo = AsyncMock(return_value=MagicMock(message_id=556))

    # Mock ContentEngine
    from app.services.content import ContentEngine
    async def mock_generate_draft(*args, **kwargs):
        draft = DraftModel(
            post_type="OWNER_IDEA",
            state="PENDING_APPROVAL",
            variants_json=json.dumps({"A": {"post_text": "Mbappé silences the haters! 👑 #HalaMadrid"}}),
            facts_json=json.dumps({"notes": "Mbappé masterclass"}),
        )
        test_session.add(draft)
        await test_session.commit()
        await test_session.refresh(draft)
        return draft

    monkeypatch.setattr(ContentEngine, "generate_draft", mock_generate_draft)

    await cb_generate_choice(update, ctx)

    # Verify query.edit_message_text called with loading indicator
    assert update.callback_query.edit_message_text.called
    loading_text = update.callback_query.edit_message_text.call_args[0][0]
    assert "⏳" in loading_text

    # Verify draft created with media_path
    from sqlalchemy import select
    res = await test_session.execute(select(DraftModel).order_by(DraftModel.id.desc()))
    draft = res.scalars().first()
    assert draft is not None
    assert draft.media_path is not None
    assert "meme_card" in draft.media_path


@pytest.mark.asyncio
async def test_cb_post_now_shows_loading_indicator(test_session, monkeypatch):
    """Verify cb_post_now gives instant loading feedback before and during publish."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.dry_run", True)

    draft = DraftModel(
        post_type="ENGAGEMENT",
        state="PENDING_APPROVAL",
        variants_json=json.dumps({"A": {"post_text": "Hala Madrid y nada más!"}}),
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    update = _make_callback_update(f"post_now|{draft.id}|A")
    progress_msg = MagicMock()
    progress_msg.delete = AsyncMock()
    update.callback_query.message.reply_text = AsyncMock(return_value=progress_msg)

    ctx = MagicMock()
    ctx.user_data = {}

    await cb_post_now(update, ctx)

    # 1. query.answer called with alert/popup text
    assert update.callback_query.answer.called
    ans_text = update.callback_query.answer.call_args[0][0]
    assert "Daabacaadda" in ans_text or "socota" in ans_text

    # 2. progress_msg replied with loading indicator
    assert update.callback_query.message.reply_text.called
    # 3. progress_msg deleted upon successful completion
    assert progress_msg.delete.called
