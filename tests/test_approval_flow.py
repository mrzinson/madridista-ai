"""Integration tests for the Telegram approval flow and photo EXIF stripping."""

import io
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image
from sqlalchemy import select

from app.db.models import AuditLogModel, DraftModel
from app.telegram_bot.handlers.approval import (
    cb_confirm_edit,
    cb_edit_start,
    cb_post_now,
    cb_reject,
    cb_schedule,
    cb_select_variant,
    handle_text_input,
    send_draft_to_owner,
)
from app.telegram_bot.handlers.photo import _strip_exif


def _make_callback_update(data: str) -> MagicMock:
    update = MagicMock()
    update.callback_query = MagicMock()
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_reply_markup = AsyncMock()
    update.callback_query.message = MagicMock()
    update.callback_query.message.reply_text = AsyncMock()
    return update


def _make_text_update(text: str) -> MagicMock:
    update = MagicMock()
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


@pytest.mark.asyncio
async def test_full_approval_flow_dry_run(test_session, monkeypatch):
    """Test sending a draft -> selecting variant -> posting in DRY_RUN."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.dry_run", True)

    # Create draft
    variants = {
        "A": {"post_text": "Hala Madrid! Variant A"},
        "B": {"post_text": "Hala Madrid! Variant B"},
        "C": {"post_text": "Hala Madrid! Variant C"},
    }
    draft = DraftModel(
        post_type="PRE_MATCH",
        state="VERIFIED",
        facts_json=json.dumps({"match": {"home_team": "Real Madrid", "away_team": "Sevilla"}}),
        variants_json=json.dumps(variants),
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    # Mock Telegram Application bot
    mock_app = MagicMock()
    mock_msg = MagicMock()
    mock_msg.message_id = 42
    mock_app.bot.send_message = AsyncMock(return_value=mock_msg)

    # 1. Send draft to owner
    await send_draft_to_owner(mock_app, draft.id, owner_chat_id=123456789, locale="so")
    mock_app.bot.send_message.assert_awaited_once()
    await test_session.refresh(draft)
    assert draft.state == "PENDING_APPROVAL"
    assert draft.telegram_message_id == 42

    # 2. Select variant B
    ctx = MagicMock()
    ctx.user_data = {}
    select_update = _make_callback_update(f"select|{draft.id}|B")
    await cb_select_variant(select_update, ctx)
    assert ctx.user_data["pending_variant"] == "B"

    # 3. Post now (DRY_RUN is True)
    post_update = _make_callback_update(f"post_now|{draft.id}|B")
    await cb_post_now(post_update, ctx)
    await test_session.refresh(draft)
    assert draft.state == "PUBLISHED"
    assert draft.chosen_variant == "B"
    assert draft.chosen_text == "Hala Madrid! Variant B"

    # Verify audit trail
    logs_res = await test_session.execute(
        select(AuditLogModel).where(AuditLogModel.entity_id == str(draft.id))
    )
    actions = [l.action for l in logs_res.scalars().all()]
    assert "sent_to_owner" in actions
    assert "approved" in actions
    assert "published_dry_run" in actions


@pytest.mark.asyncio
async def test_edit_flow(test_session, monkeypatch):
    """Test Edit -> text input -> Confirm Edit."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.dry_run", True)

    draft = DraftModel(
        post_type="NEXT_DAY",
        state="PENDING_APPROVAL",
        variants_json=json.dumps({"A": {"post_text": "Old text"}}),
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    ctx = MagicMock()
    ctx.user_data = {}

    # 1. Click Edit
    await cb_edit_start(_make_callback_update(f"edit|{draft.id}"), ctx)
    assert ctx.user_data["editing_draft_id"] == draft.id

    # 2. Send new text
    await handle_text_input(_make_text_update("Brand new edited Madridista text!"), ctx)
    assert ctx.user_data["pending_edit_text"] == "Brand new edited Madridista text!"

    # 3. Confirm Edit
    await cb_confirm_edit(_make_callback_update(f"confirm_edit|{draft.id}"), ctx)
    await test_session.refresh(draft)
    assert draft.chosen_variant == "EDITED"
    assert draft.chosen_text == "Brand new edited Madridista text!"


@pytest.mark.asyncio
async def test_schedule_and_reject_flow(test_session, monkeypatch):
    """Test +30m scheduling and Reject button."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.dry_run", True)

    d1 = DraftModel(
        post_type="TABLE_SNAPSHOT",
        state="PENDING_APPROVAL",
        variants_json=json.dumps({"A": {"post_text": "Top of the league!"}}),
    )
    d2 = DraftModel(
        post_type="ENGAGEMENT",
        state="PENDING_APPROVAL",
        variants_json=json.dumps({"A": {"post_text": "Who is MOTM?"}}),
    )
    test_session.add_all([d1, d2])
    await test_session.commit()
    await test_session.refresh(d1)
    await test_session.refresh(d2)

    ctx = MagicMock()
    ctx.user_data = {}

    # Schedule d1 +30m
    await cb_schedule(_make_callback_update(f"sched_30m|{d1.id}|A"), ctx)
    await test_session.refresh(d1)
    assert d1.state == "SCHEDULED"
    assert d1.scheduled_at is not None

    # Reject d2
    await cb_reject(_make_callback_update(f"reject|{d2.id}"), ctx)
    await test_session.refresh(d2)
    assert d2.state == "REJECTED"


def test_strip_exif_removes_metadata():
    """Verify _strip_exif strips all EXIF tags from JPEG bytes."""
    img = Image.new("RGB", (50, 50), color="white")
    exif = Image.Exif()
    exif[0x010F] = "Canon"  # Make tag
    exif[0x0110] = "EOS R5"  # Model tag
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    raw_with_exif = buf.getvalue()

    # Confirm EXIF is present before stripping
    loaded_before = Image.open(io.BytesIO(raw_with_exif))
    assert len(loaded_before.getexif()) > 0

    cleaned = _strip_exif(raw_with_exif, "JPEG")
    loaded_after = Image.open(io.BytesIO(cleaned))
    assert len(loaded_after.getexif()) == 0
