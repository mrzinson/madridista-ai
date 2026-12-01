"""Tests for the image branding, vision analysis, and photo intake pipeline."""

from __future__ import annotations

import io
import json
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from app.clients.gemini import DraftVariant, GeneratedVariantsResponse
from app.db.models import DraftModel
from app.telegram_bot.handlers.photo import _strip_exif, handle_photo


def _create_dummy_image_bytes() -> bytes:
    img = Image.new("RGB", (200, 200), color=(255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_handle_photo_vision_and_watermark_flow(test_session, monkeypatch, tmp_path):
    """Test that sending a photo applies watermark, analyzes with vision, and drafts variants."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.photo.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.photo.settings.media_dir", tmp_path)

    # Mock Telegram Update & Message
    update = MagicMock()
    msg = MagicMock()
    msg.message_id = 999
    msg.document = None
    msg.caption = "Look at these barking dogs after 2-1 defeat"

    photo_item = MagicMock()
    photo_item.file_size = 50000

    dummy_bytes = _create_dummy_image_bytes()
    mock_file = MagicMock()
    async def mock_download(buf):
        buf.write(dummy_bytes)
    mock_file.download_to_memory = AsyncMock(side_effect=mock_download)
    photo_item.get_file = AsyncMock(return_value=mock_file)

    msg.photo = [photo_item]
    status_msg = MagicMock()
    status_msg.delete = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status_msg)
    sent_photo_msg = MagicMock()
    sent_photo_msg.message_id = 1000
    msg.reply_photo = AsyncMock(return_value=sent_photo_msg)

    update.message = msg

    # Mock context
    ctx = MagicMock()
    ctx.user_data = {"locale": "so", "photo_draft_id": None}

    # Mock Gemini Vision response with Somali translations & AI recommendation
    fake_variants = GeneratedVariantsResponse(
        A=DraftVariant(
            post_text="They bark when we stumble, but kings always reign! 👑 #HalaMadrid",
            somali_translation="Way qayliyaan markaan kufno, laakiin boqorrada mar walba way taliyaan!",
        ),
        B=DraftVariant(
            post_text="Celebrating a 2-1 like they won the Champions League! 😂 #RealMadrid",
            somali_translation="Waxay u dabaaldegayaan 2-1 sidii inay Champions League qaadeen!",
        ),
        C=DraftVariant(
            post_text="15 UCLs. Remontada is in our DNA. 👑🤍 #HalaMadrid",
            somali_translation="15 Champions League. Soo laabashadu dhiiggeenna ayay ku jirtaa!",
        ),
        recommended_variant="A",
        recommendation_reason_so="Variant A baa si fiican ula jaanqaadaysa meme-ka eyda.",
    )
    mock_gemini = MagicMock()
    mock_gemini.generate_image_post_variants = AsyncMock(return_value=(fake_variants, []))
    monkeypatch.setattr("app.telegram_bot.handlers.photo.GeminiClient", lambda: mock_gemini)

    # Execute handler (even if stale photo_draft_id is present without AWAITING_PHOTO, must start fresh!)
    ctx.user_data["photo_draft_id"] = 99999
    await handle_photo(update, ctx)

    # Verify status message sent and photo sent with markup
    assert msg.reply_text.called
    assert msg.reply_photo.called

    # Verify database has created a PHOTO_POST draft
    from sqlalchemy import select
    res = await test_session.execute(select(DraftModel).where(DraftModel.post_type == "PHOTO_POST"))
    draft = res.scalars().first()
    assert draft is not None
    assert draft.state == "PENDING_APPROVAL"
    assert "upload_999" in draft.media_path or "branded_999" in draft.media_path

    variants_saved = json.loads(draft.variants_json)
    assert "Variant A" not in variants_saved["A"]["post_text"]
    assert "15 UCLs" in variants_saved["C"]["post_text"]
    assert variants_saved["_recommendation"]["variant"] == "A"
    assert "Turjumaad" not in variants_saved["A"]["post_text"]
