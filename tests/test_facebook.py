"""Tests for Facebook Graph API client using httpx.MockTransport."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import pytest
import httpx

from app.clients.facebook import (
    FacebookClient,
    FacebookError,
    FacebookAuthError,
    FacebookRateLimitError,
)


@pytest.mark.asyncio
async def test_facebook_dry_run_mode():
    """In DRY_RUN mode, no network requests are made, returns simulated IDs."""
    client = FacebookClient(
        page_id="test_page_123",
        page_access_token="test_token",
        dry_run=True,
    )
    # Text publish
    res_text = await client.publish_text("Hala Madrid! 🤍")
    assert "sim_post_" in res_text["id"]
    assert "permalink_url" in res_text

    # Photo publish
    # Create dummy temp image
    tmp_img = Path("data/media/test_dummy.jpg")
    tmp_img.parent.mkdir(parents=True, exist_ok=True)
    tmp_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")  # Minimal JPEG header
    try:
        res_photo = await client.publish_photo("Matchday photo!", tmp_img)
        assert "sim_photo_" in res_photo["id"]
        assert "permalink_url" in res_photo
    finally:
        if tmp_img.exists():
            tmp_img.unlink()

    # Schedule post
    future_time = datetime.now(timezone.utc) + timedelta(hours=2)
    res_sched = await client.schedule_post("Scheduled text", future_time)
    assert "sim_sched_" in res_sched["id"]
    assert res_sched["scheduled_publish_time"] > 0


@pytest.mark.asyncio
async def test_facebook_publish_text_live_mock():
    """Test real API flow using MockTransport for text post."""
    captured_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.method == "POST" and request.url.path.endswith("/feed"):
            return httpx.Response(200, json={"id": "111_222"})
        if request.method == "GET" and "111_222" in request.url.path:
            return httpx.Response(200, json={"permalink_url": "https://facebook.com/111/posts/222"})
        return httpx.Response(404, json={"error": "Not found"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = FacebookClient(
            page_id="111",
            page_access_token="EAABvalid_token_xyz",
            dry_run=False,
            http_client=http_client,
        )
        res = await client.publish_text("Real Madrid win 2-0! 🤍")

    assert res["id"] == "111_222"
    assert res["permalink_url"] == "https://facebook.com/111/posts/222"
    assert len(captured_requests) >= 1
    # Check POST body sent message and access_token
    post_req = captured_requests[0]
    assert b"Real+Madrid+win+2-0" in post_req.content or b"Real Madrid" in post_req.content


@pytest.mark.asyncio
async def test_facebook_publish_photo_mock():
    """Test photo post via multipart upload."""
    captured_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.method == "POST" and request.url.path.endswith("/photos"):
            return httpx.Response(200, json={"id": "photo_789", "post_id": "post_789"})
        if request.method == "GET" and "post_789" in request.url.path:
            return httpx.Response(200, json={"permalink_url": "https://facebook.com/photo/789"})
        return httpx.Response(404, json={"error": "Not found"})

    tmp_img = Path("data/media/test_photo_unit.jpg")
    tmp_img.parent.mkdir(parents=True, exist_ok=True)
    tmp_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 50)

    try:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http_client:
            client = FacebookClient(
                page_id="111",
                page_access_token="EAABvalid_token_xyz",
                dry_run=False,
                http_client=http_client,
            )
            res = await client.publish_photo("Photo post caption! 👑", tmp_img)

        assert res["id"] == "photo_789"
        assert res["post_id"] == "post_789"
        assert res["permalink_url"] == "https://facebook.com/photo/789"
    finally:
        if tmp_img.exists():
            tmp_img.unlink()


@pytest.mark.asyncio
async def test_facebook_schedule_post_timing():
    """Posts > 10m away are scheduled with published=false; posts < 10m are posted immediately."""
    scheduled_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        scheduled_calls.append(request)
        return httpx.Response(200, json={"id": "feed_sched_123"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = FacebookClient(
            page_id="111",
            page_access_token="EAABvalid_token_xyz",
            dry_run=False,
            http_client=http_client,
        )

        # 1. Post scheduled 3 hours in the future
        future_time = datetime.now(timezone.utc) + timedelta(hours=3)
        res = await client.schedule_post("Will play later", future_time)
        assert res["id"] == "feed_sched_123"
        assert len(scheduled_calls) == 1
        body_str = scheduled_calls[0].content.decode("utf-8")
        assert "published=false" in body_str
        assert "scheduled_publish_time" in body_str

        # 2. Post scheduled 5 minutes in the future (< 10 min window) -> immediate publish
        soon_time = datetime.now(timezone.utc) + timedelta(minutes=5)
        res_soon = await client.schedule_post("Kickoff very soon!", soon_time)
        assert res_soon["id"] == "feed_sched_123"
        body_soon = scheduled_calls[1].content.decode("utf-8")
        assert "published=false" not in body_soon


@pytest.mark.asyncio
async def test_facebook_idempotency_after_timeout():
    """If POST times out, check get_recent_posts to prevent duplicate posting."""
    post_text = "Unique match reaction after timeout! 🤍"
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST":
            # Simulate network timeout on the publish POST
            raise httpx.ReadTimeout("Connection timed out")
        if request.method == "GET" and request.url.path.endswith("/feed"):
            # Return recent posts showing the post actually succeeded on Facebook's side
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "existing_post_999",
                            "message": post_text,
                            "created_time": "2026-11-28T12:00:00+0000",
                            "permalink_url": "https://facebook.com/existing_post_999",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = FacebookClient(
            page_id="111",
            page_access_token="EAABvalid_token_xyz",
            dry_run=False,
            http_client=http_client,
        )
        res = await client.publish_text(post_text)

    assert res["id"] == "existing_post_999"
    assert res["permalink_url"] == "https://facebook.com/existing_post_999"


@pytest.mark.asyncio
async def test_facebook_auth_and_rate_limit_errors():
    """Verify FacebookAuthError on 401/403 and FacebookRateLimitError on 429."""
    def auth_err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "Invalid OAuth access token", "code": 190, "type": "OAuthException"}},
        )

    def rate_err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "Application request limit reached", "code": 32, "type": "OAuthException"}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(auth_err_handler)) as http_client:
        client = FacebookClient(page_id="111", page_access_token="expired_token", dry_run=False, http_client=http_client)
        with pytest.raises(FacebookAuthError) as exc_info:
            await client.publish_text("Test")
        assert "Invalid OAuth" in str(exc_info.value)
        assert exc_info.value.status_code == 401

    async with httpx.AsyncClient(transport=httpx.MockTransport(rate_err_handler)) as http_client:
        client = FacebookClient(page_id="111", page_access_token="valid_token", dry_run=False, http_client=http_client)
        with pytest.raises(FacebookRateLimitError) as exc_info:
            await client.publish_text("Test")
        assert "limit reached" in str(exc_info.value)


@pytest.mark.asyncio
async def test_facebook_token_health():
    """Verify token_health checks."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": "page_12345", "name": "Madridista AI Fan Page"})
        return httpx.Response(400)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = FacebookClient(page_id="page_12345", page_access_token="valid_token_xyz", dry_run=False, http_client=http_client)
        health = await client.token_health()

    assert health["valid"] is True
    assert health["page_name"] == "Madridista AI Fan Page"


@pytest.mark.asyncio
async def test_cb_post_now_live_mode_integration(test_session, monkeypatch):
    """Test cb_post_now in live mode (DRY_RUN=False) creates PostModel record."""
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, MagicMock
    from sqlalchemy import select
    from app.config import settings
    from app.db.models import DraftModel, PostModel, SettingsModel
    from app.telegram_bot.handlers.approval import cb_post_now

    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.approval.get_session", mock_get_session)
    monkeypatch.setattr(settings, "dry_run", False)

    # Mock FacebookClient methods
    mock_fb = MagicMock()
    mock_fb.publish_text = AsyncMock(
        return_value={"id": "live_fb_123", "permalink_url": "https://facebook.com/posts/live_fb_123"}
    )
    mock_fb.publish_photo = AsyncMock(
        return_value={"id": "live_fb_123", "post_id": "live_fb_123", "permalink_url": "https://facebook.com/posts/live_fb_123"}
    )
    mock_fb.publish_story = AsyncMock(
        return_value={"post_id": "live_story_123"}
    )
    monkeypatch.setattr("app.telegram_bot.handlers.approval.FacebookClient", lambda: mock_fb)

    # Insert test draft
    draft = DraftModel(
        post_type="FULL_TIME",
        state="PENDING_APPROVAL",
        variants_json=json.dumps({"A": {"post_text": "Live win 3-0! 🤍"}}),
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    # Trigger cb_post_now
    update = MagicMock()
    update.callback_query = MagicMock()
    update.callback_query.data = f"post_now|{draft.id}|A"
    update.callback_query.answer = AsyncMock()
    update.callback_query.message.reply_text = AsyncMock()

    ctx = MagicMock()
    ctx.user_data = {}

    await cb_post_now(update, ctx)

    # Verify draft updated and PostModel record created
    await test_session.refresh(draft)
    assert draft.state == "PUBLISHED"
    assert draft.chosen_variant == "A"

    post_res = await test_session.execute(
        select(PostModel).where(PostModel.draft_id == draft.id)
    )
    post = post_res.scalars().first()
    assert post is not None
    assert post.fb_post_id == "live_fb_123"
    assert post.permalink == "https://facebook.com/posts/live_fb_123"
    assert post.message == "Live win 3-0! 🤍"
    update.callback_query.message.reply_text.assert_awaited()


@pytest.mark.asyncio
async def test_facebook_publish_story_dry_run():
    """Test publish_story in DRY_RUN mode."""
    client = FacebookClient(page_id="test_page", page_access_token="test_tok", dry_run=True)
    tmp_img = Path("data/media/test_story_dummy.jpg")
    tmp_img.parent.mkdir(parents=True, exist_ok=True)
    tmp_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")
    try:
        res = await client.publish_story(tmp_img)
        assert res["success"] is True
        assert "sim_story_" in res["post_id"]
    finally:
        if tmp_img.exists():
            tmp_img.unlink()

