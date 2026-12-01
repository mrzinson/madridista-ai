"""Tests for interactive /post two-option image flow, visual meme service, and post_now loading indicator."""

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
from app.services.visual_meme import VisualMemeResult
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
    """Verify /post displays Step 1 keyboard with 'ask_image_type' and 'text_only'."""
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
    markup = call_args.kwargs.get("reply_markup")
    assert "📸" in prompt_sent or "Sawir" in prompt_sent
    assert markup is not None
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert "gen_choice|ask_image_type" in callbacks
    assert "gen_choice|text_only" in callbacks
    assert ctx.user_data["pending_post_idea"] == "El Clásico hype"


@pytest.mark.asyncio
async def test_cb_generate_choice_ask_image_type_shows_two_options():
    """Verify clicking 'Haa, Sawir Ku Dar' shows the two image options: design_card & visual_meme."""
    update = _make_callback_update("gen_choice|ask_image_type")
    ctx = MagicMock()
    ctx.user_data = {"pending_post_idea": "Vini Jr celebration", "locale": "so"}

    await cb_generate_choice(update, ctx)

    assert update.callback_query.edit_message_text.called
    call_args = update.callback_query.edit_message_text.call_args
    markup = call_args.kwargs.get("reply_markup")
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert "gen_choice|design_card" in callbacks
    assert "gen_choice|visual_meme" in callbacks
    assert "gen_choice|back" in callbacks


@pytest.mark.asyncio
async def test_cb_generate_choice_design_card(test_session, monkeypatch, tmp_path):
    """Verify choosing 'design_card' generates a branded quote design card and attaches to draft."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.services.image_branding.OUTPUT_MEDIA_DIR", tmp_path)

    update = _make_callback_update("gen_choice|design_card")
    ctx = MagicMock()
    ctx.user_data = {"pending_post_idea": "Mbappé masterclass"}
    ctx.application = MagicMock()
    ctx.application.bot.send_message = AsyncMock(return_value=MagicMock(message_id=555))
    ctx.application.bot.send_photo = AsyncMock(return_value=MagicMock(message_id=556))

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

    assert update.callback_query.edit_message_text.called
    loading_text = update.callback_query.edit_message_text.call_args[0][0]
    assert "⏳" in loading_text

    from sqlalchemy import select
    res = await test_session.execute(select(DraftModel).order_by(DraftModel.id.desc()))
    draft = res.scalars().first()
    assert draft is not None
    assert draft.media_path is not None
    assert "quote_card" in draft.media_path


@pytest.mark.asyncio
async def test_cb_generate_choice_visual_meme(test_session, monkeypatch, tmp_path):
    """Verify choosing 'visual_meme' fetches/generates a visual image and writes vision-based variants."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)

    # Create a real temporary JPEG image
    img_path = tmp_path / "watermarked_visual_meme.jpg"
    Image.new("RGB", (400, 400), color=(20, 40, 80)).save(img_path, format="JPEG")

    async def mock_obtain_visual_meme(session=None, topic="", mode="auto"):
        return VisualMemeResult(
            image_path=img_path,
            source="social_meme",
            title="Barca fans watching Madrid lift another trophy",
            origin_url="https://reddit.com/r/realmadrid/123",
        )

    monkeypatch.setattr("app.services.visual_meme.obtain_visual_meme", mock_obtain_visual_meme)

    fake_variants = GeneratedVariantsResponse(
        A=DraftVariant(post_text="Rival fans watching from home again 😂 #HalaMadrid"),
        B=DraftVariant(post_text="Another trophy night at the Bernabéu! 👑 #RealMadrid"),
        C=DraftVariant(post_text="15 UCLs and counting. Keep barking! 🤍 #HalaMadrid"),
    )
    mock_gemini = MagicMock()
    mock_gemini.generate_image_post_variants = AsyncMock(return_value=(fake_variants, []))
    monkeypatch.setattr("app.clients.gemini.GeminiClient", lambda: mock_gemini)

    update = _make_callback_update("gen_choice|visual_meme")
    ctx = MagicMock()
    ctx.user_data = {"pending_post_idea": ""}
    ctx.application = MagicMock()
    ctx.application.bot.send_message = AsyncMock(return_value=MagicMock(message_id=777))
    ctx.application.bot.send_photo = AsyncMock(return_value=MagicMock(message_id=778))

    await cb_generate_choice(update, ctx)

    from sqlalchemy import select
    res = await test_session.execute(select(DraftModel).order_by(DraftModel.id.desc()))
    draft = res.scalars().first()
    assert draft is not None
    assert draft.post_type == "PHOTO_POST"
    assert draft.media_path == str(img_path)
    variants = json.loads(draft.variants_json)
    assert "Rival fans" in variants["A"]["post_text"]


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

    assert update.callback_query.answer.called
    ans_text = update.callback_query.answer.call_args[0][0]
    assert "Daabacaadda" in ans_text or "socota" in ans_text
    assert update.callback_query.message.reply_text.called
    assert progress_msg.delete.called


@pytest.mark.asyncio
async def test_send_draft_includes_somali_translation_and_ai_recommendation_only_in_telegram(
    test_session, monkeypatch
):
    """Somali translation & AI recommendation show in Telegram preview, NEVER posted to Facebook."""
    from app.telegram_bot.handlers.approval import send_draft_to_owner

    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.dry_run", True)

    variants_payload = {
        "A": {
            "post_text": "We lost today, but 15 UCLs say we rise again. #HalaMadrid",
            "somali_translation": "Maanta waan guuldarreysannay, laakiin 15 Champions League baa caddeynaya inaan soo laabanno.",
        },
        "B": {
            "post_text": "Bad night at the office. Real Madrid always answers back! 🤍",
            "somali_translation": "Habeen xun oo garoonka ah. Real Madrid mar walba way jawaabtaa!",
        },
        "C": {
            "post_text": "One defeat won't erase the kings of Europe. Trust the badge. 👑",
            "somali_translation": "Hal guuldarro ma tirtiri doonto boqorrada Yurub. Aamin astaanta.",
        },
        "_recommendation": {
            "variant": "C",
            "reason_so": "Variant C wuxuu taageerayaasha siinayaa kalsooni iyo midnimo guuldarrada kadib.",
        },
    }
    draft = DraftModel(
        post_type="OWNER_IDEA",
        state="VERIFIED",
        variants_json=json.dumps(variants_payload),
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    mock_app = MagicMock()
    mock_app.bot.send_message = AsyncMock(return_value=MagicMock(message_id=901))

    await send_draft_to_owner(mock_app, draft.id, owner_chat_id=123456, locale="so")

    sent_text = mock_app.bot.send_message.call_args.kwargs["text"]
    assert "Turjumaad:" in sent_text
    assert "Maanta waan guuldarreysannay" in sent_text
    assert "Talada AI-ga:" in sent_text
    assert "Variant C" in sent_text

    # Verify publishing Variant C sends ONLY English post_text to Facebook
    published_messages = []
    mock_fb = MagicMock()
    async def mock_publish_text(message: str):
        published_messages.append(message)
        return {"id": "fb_99", "permalink_url": "https://fb.com/99"}
    mock_fb.publish_text = AsyncMock(side_effect=mock_publish_text)
    mock_fb.publish_story = AsyncMock()
    monkeypatch.setattr("app.telegram_bot.handlers.approval.FacebookClient", lambda: mock_fb)

    upd = _make_callback_update(f"post_now|{draft.id}|C")
    ctx = MagicMock()
    ctx.user_data = {}
    await cb_post_now(upd, ctx)

    assert published_messages == ["One defeat won't erase the kings of Europe. Trust the badge. 👑"]
    assert "Turjumaad" not in published_messages[0]
    assert "Talada" not in published_messages[0]


@pytest.mark.asyncio
async def test_natural_language_text_without_command_creates_draft(test_session, monkeypatch):
    """Plain Somali/English message without /post creates a draft matching the instruction."""
    from app.telegram_bot.handlers.approval import handle_text_input
    from app.services.content import ContentEngine

    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.approval.settings.owner_chat_id", 123456)

    captured_extra = {}
    async def mock_generate_draft(self, session, post_type, facts, extra_context=None, **kwargs):
        captured_extra.update(extra_context or {})
        d = DraftModel(
            post_type=post_type,
            state="VERIFIED",
            facts_json=facts.model_dump_json(),
            variants_json=json.dumps({
                "A": {"post_text": "Tough loss tonight, Madridistas. We bounce back stronger! 🤍", "somali_translation": "Guuldarro adag caawa, waan soo laabanaynaa!"},
                "B": {"post_text": "Not our night, keep your heads up! #HalaMadrid", "somali_translation": "Habeenkeennii ma ahayn, madaxa kor u qaada!"},
                "C": {"post_text": "We lose battles, never wars. Hala Madrid! 👑", "somali_translation": "Dagaal yar waan luminnaa, laakiin guud ahaan waan adkaannaa."},
                "_recommendation": {"variant": "C", "reason_so": "Variant C baa ugu xamaasad badan."},
            }),
        )
        session.add(d)
        await session.commit()
        await session.refresh(d)
        return d

    monkeypatch.setattr(ContentEngine, "generate_draft", mock_generate_draft)

    update = MagicMock()
    update.message = MagicMock()
    update.message.text = "ar maanta real madrid waa laga badiyay ee post dhiirrigelin ah ka samee"
    wait_msg = MagicMock()
    wait_msg.delete = AsyncMock()
    update.message.reply_text = AsyncMock(return_value=wait_msg)

    ctx = MagicMock()
    ctx.user_data = {"locale": "so"}
    ctx.application = MagicMock()
    ctx.application.bot.send_message = AsyncMock(return_value=MagicMock(message_id=950))

    await handle_text_input(update, ctx)

    assert captured_extra.get("idea_text") == update.message.text
    assert ctx.application.bot.send_message.called
    sent_preview = ctx.application.bot.send_message.call_args.kwargs["text"]
    assert "Talada AI-ga" in sent_preview
    assert "Turjumaad" in sent_preview

