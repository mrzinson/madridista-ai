"""Tests for Facebook comment ingestion, Gemini classification, reply drafting, and approval flow."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from contextlib import asynccontextmanager
import pytest
from sqlalchemy import select

from app.clients.gemini import CommentAnalysisResponse
from app.db.models import CommentModel, PostModel, ReplyModel, SettingsModel
from app.services.replies import RepliesService, send_reply_draft_to_owner
from app.telegram_bot.handlers.approval import (
    cb_reply_approve,
    cb_reply_edit,
    cb_reply_skip,
    handle_text_input,
)


@pytest.mark.asyncio
async def test_replies_service_polling_and_classification(test_session):
    """Test polling comments on a post: praise & banter get replies, spam is discarded."""
    # Create test post
    post = PostModel(
        fb_post_id="post_999",
        message="2-0 win over Valencia! Hala Madrid! 🤍",
        published_at=datetime.now(timezone.utc),
    )
    test_session.add(post)
    await test_session.commit()
    await test_session.refresh(post)

    raw_comments = [
        {"id": "c_1", "message": "Best team in the world! 🤍", "from": {"name": "Ahmed"}, "created_time": "2026-11-28T12:00:00Z"},
        {"id": "c_2", "message": "Barca is still better, you got lucky", "from": {"name": "Carlos"}, "created_time": "2026-11-28T12:05:00Z"},
        {"id": "c_3", "message": "Buy cheap crypto & tickets at http://bad.link", "from": {"name": "Bot123"}, "created_time": "2026-11-28T12:10:00Z"},
    ]

    mock_fb = MagicMock()
    mock_fb.get_comments = AsyncMock(return_value=raw_comments)

    async def mock_analyze(comment_text: str, post_text: str) -> CommentAnalysisResponse:
        if "Best team" in comment_text:
            return CommentAnalysisResponse(
                category="praise",
                should_reply=True,
                reply_text="Crown never slips! 👑",
            )
        elif "lucky" in comment_text:
            return CommentAnalysisResponse(
                category="banter",
                should_reply=True,
                reply_text="Check the trophy cabinet and weep! 🤍",
            )
        else:
            return CommentAnalysisResponse(
                category="spam",
                should_reply=False,
                reply_text=None,
            )

    mock_gemini = MagicMock()
    mock_gemini.analyze_comment = AsyncMock(side_effect=mock_analyze)

    service = RepliesService(facebook_client=mock_fb, gemini_client=mock_gemini)
    replies = await service.poll_comments_for_post(test_session, post)

    # 3 comments saved
    c_res = await test_session.execute(select(CommentModel).where(CommentModel.post_id == post.id))
    saved_comments = c_res.scalars().all()
    assert len(saved_comments) == 3

    # Only 2 replies drafted (spam skipped)
    assert len(replies) == 2
    reply_texts = [r.reply_text for r in replies]
    assert "Crown never slips! 👑" in reply_texts
    assert "Check the trophy cabinet and weep! 🤍" in reply_texts

    # Check classifications
    spam_c = next(c for c in saved_comments if c.fb_comment_id == "c_3")
    assert spam_c.classification == "spam"
    assert spam_c.is_replied is False


@pytest.mark.asyncio
async def test_replies_idempotency_prevents_duplicate_processing(test_session):
    """Running poll twice on the same comments does not duplicate records."""
    post = PostModel(
        fb_post_id="post_idem",
        message="Post text",
        published_at=datetime.now(timezone.utc),
    )
    test_session.add(post)
    await test_session.commit()
    await test_session.refresh(post)

    raw_comments = [
        {"id": "c_idem_1", "message": "Great win!", "from": {"name": "Fan"}, "created_time": "2026-11-28T12:00:00Z"},
    ]
    mock_fb = MagicMock()
    mock_fb.get_comments = AsyncMock(return_value=raw_comments)

    mock_gemini = MagicMock()
    mock_gemini.analyze_comment = AsyncMock(
        return_value=CommentAnalysisResponse(category="praise", should_reply=True, reply_text="Hala Madrid! 🤍")
    )

    service = RepliesService(facebook_client=mock_fb, gemini_client=mock_gemini)

    # Round 1
    r1 = await service.poll_comments_for_post(test_session, post)
    assert len(r1) == 1

    # Round 2: same comments returned by Facebook
    r2 = await service.poll_comments_for_post(test_session, post)
    assert len(r2) == 0  # Ignored as duplicate

    all_comments = (await test_session.execute(select(CommentModel))).scalars().all()
    assert len(all_comments) == 1


@pytest.mark.asyncio
async def test_send_reply_draft_to_owner(test_session):
    """Test Telegram message formatting and delivery for pending reply."""
    comment = CommentModel(
        fb_comment_id="c_owner_1",
        fb_post_id="p_1",
        author_id="Ali Madrid",
        message="Are we winning the Champions League?",
        classification="question",
        is_replied=False,
        created_at=datetime.now(timezone.utc),
    )
    test_session.add(comment)
    await test_session.flush()

    reply = ReplyModel(
        comment_id=comment.id,
        reply_text="Number 16 is loading! 🤍",
        state="PENDING_APPROVAL",
    )
    test_session.add(reply)
    await test_session.commit()
    await test_session.refresh(reply)

    mock_app = MagicMock()
    mock_app.bot.send_message = AsyncMock()

    await send_reply_draft_to_owner(
        app=mock_app,
        reply_id=reply.id,
        session=test_session,
        owner_chat_id=12345,
        locale="so",
    )

    mock_app.bot.send_message.assert_awaited_once()
    call_kwargs = mock_app.bot.send_message.await_args.kwargs
    assert call_kwargs["chat_id"] == 12345
    assert "Ali Madrid" in call_kwargs["text"]
    assert "Number 16 is loading" in call_kwargs["text"]
    assert call_kwargs["reply_markup"] is not None


@pytest.mark.asyncio
async def test_reply_approval_and_skip_flows(test_session, monkeypatch):
    """Test approving and skipping comment replies via Telegram callback queries."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)

    # Mock FacebookClient
    mock_fb = MagicMock()
    mock_fb.reply_to_comment = AsyncMock(return_value={"id": "fb_reply_success_777"})
    monkeypatch.setattr("app.telegram_bot.handlers.approval.FacebookClient", lambda: mock_fb)

    # Setup DB models
    c1 = CommentModel(
        fb_comment_id="c_app_1",
        fb_post_id="p_1",
        author_id="Fan1",
        message="Nice game",
        is_replied=False,
        created_at=datetime.now(timezone.utc),
    )
    c2 = CommentModel(
        fb_comment_id="c_app_2",
        fb_post_id="p_1",
        author_id="Fan2",
        message="Meh game",
        is_replied=False,
        created_at=datetime.now(timezone.utc),
    )
    test_session.add_all([c1, c2])
    await test_session.flush()

    rep1 = ReplyModel(comment_id=c1.id, reply_text="Thank you! 🤍", state="PENDING_APPROVAL")
    rep2 = ReplyModel(comment_id=c2.id, reply_text="Winning is winning 👑", state="PENDING_APPROVAL")
    test_session.add_all([rep1, rep2])
    await test_session.commit()
    await test_session.refresh(rep1)
    await test_session.refresh(rep2)

    # 1. Approve rep1
    update1 = MagicMock()
    update1.callback_query = MagicMock()
    update1.callback_query.data = f"reply_approve|{rep1.id}"
    update1.callback_query.answer = AsyncMock()
    update1.callback_query.edit_message_reply_markup = AsyncMock()
    update1.callback_query.message = MagicMock()
    update1.callback_query.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.user_data = {}

    await cb_reply_approve(update1, ctx)
    await test_session.refresh(rep1)
    await test_session.refresh(c1)
    assert rep1.state == "PUBLISHED"
    assert rep1.fb_reply_id == "fb_reply_success_777"
    assert c1.is_replied is True
    mock_fb.reply_to_comment.assert_awaited_once_with(comment_id="c_app_1", message="Thank you! 🤍")

    # 2. Skip rep2
    update2 = MagicMock()
    update2.callback_query = MagicMock()
    update2.callback_query.data = f"reply_skip|{rep2.id}"
    update2.callback_query.answer = AsyncMock()
    update2.callback_query.edit_message_reply_markup = AsyncMock()
    update2.callback_query.message = MagicMock()
    update2.callback_query.message.reply_text = AsyncMock()

    await cb_reply_skip(update2, ctx)
    await test_session.refresh(rep2)
    assert rep2.state == "SKIPPED"


@pytest.mark.asyncio
async def test_reply_edit_flow(test_session, monkeypatch):
    """Test editing a comment reply draft before approval."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)

    comment = CommentModel(
        fb_comment_id="c_edit_1",
        fb_post_id="p_1",
        author_id="Fan3",
        message="What a match!",
        is_replied=False,
        created_at=datetime.now(timezone.utc),
    )
    test_session.add(comment)
    await test_session.flush()

    reply = ReplyModel(comment_id=comment.id, reply_text="Draft text", state="PENDING_APPROVAL")
    test_session.add(reply)
    await test_session.commit()
    await test_session.refresh(reply)

    ctx = MagicMock()
    ctx.user_data = {}

    # Step 1: Click edit button
    update_btn = MagicMock()
    update_btn.callback_query = MagicMock()
    update_btn.callback_query.data = f"reply_edit|{reply.id}"
    update_btn.callback_query.answer = AsyncMock()
    update_btn.callback_query.message = MagicMock()
    update_btn.callback_query.message.reply_text = AsyncMock()

    await cb_reply_edit(update_btn, ctx)
    assert ctx.user_data["awaiting"] == "AWAITING_REPLY_EDIT_TEXT"
    assert ctx.user_data["editing_reply_id"] == reply.id

    # Step 2: Send edited text
    update_text = MagicMock()
    update_text.message = MagicMock()
    update_text.message.text = "Edited witty fan reply! 🤍"
    update_text.message.reply_text = AsyncMock()

    await handle_text_input(update_text, ctx)
    await test_session.refresh(reply)

    assert reply.reply_text == "Edited witty fan reply! 🤍"
    assert "awaiting" not in ctx.user_data
    update_text.message.reply_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_poll_all_recent_posts_deduplicates_short_and_full_ids(test_session):
    """Verify poll_all_recent_posts avoids duplicating posts when feed returns pageid_postid."""
    p_short = PostModel(
        fb_post_id="99887766",
        message="Existing photo post",
        published_at=datetime.now(timezone.utc),
    )
    test_session.add(p_short)
    await test_session.commit()

    mock_fb = MagicMock()
    mock_fb.get_recent_posts = AsyncMock(
        return_value=[{"id": "1430936293443250_99887766", "message": "Existing photo post"}]
    )
    mock_fb.get_comments = AsyncMock(return_value=[])

    service = RepliesService(facebook_client=mock_fb, gemini_client=MagicMock())
    await service.poll_all_recent_posts(test_session)

    # Should only call get_comments once (no duplicate DB row created)
    assert mock_fb.get_comments.await_count == 1
    rows = (await test_session.execute(select(PostModel))).scalars().all()
    assert len(rows) == 1
