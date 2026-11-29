"""Unit tests for NewsEngine: RSS parsing, deduplication, Gemini reactions, and publishing."""

from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from sqlalchemy import select

from app.db.models import AuditLogModel, DraftModel, PostModel
from app.services.news_engine import (
    NewsEngine,
    NewsStory,
    clean_html,
    filter_uncovered_stories,
)


def test_clean_html():
    raw = "<p>Real Madrid have <b>confirmed</b> Valverde&#8217;s injury &amp; timeline.</p>"
    cleaned = clean_html(raw)
    assert "<p>" not in cleaned
    assert "<b>" not in cleaned
    assert "Valverde’s" in cleaned or "Valverde's" in cleaned
    assert "injury & timeline" in cleaned


def test_news_story_deterministic_hash():
    s1 = NewsStory(
        title="Mbappe signs new sponsorship deal!",
        summary="A major announcement in Madrid.",
        link="https://example.com/1",
        source="Football España",
    )
    s2 = NewsStory(
        title="  mbappe signs NEW SPONSORSHIP deal!  ",
        summary="Different summary.",
        link="https://example.com/2",
        source="Managing Madrid",
    )
    assert s1.story_id == s2.story_id


@pytest.mark.asyncio
async def test_filter_uncovered_stories(test_session):
    s1 = NewsStory(title="Story One", summary="Summary 1", link="http://1", source="Source 1")
    s2 = NewsStory(title="Story Two", summary="Summary 2", link="http://2", source="Source 2")

    # Add s1 to audit log as already published
    audit = AuditLogModel(
        entity_type="news_story",
        entity_id=s1.story_id,
        action="published",
        new_state="PUBLISHED",
    )
    test_session.add(audit)
    await test_session.commit()

    uncovered = await filter_uncovered_stories(test_session, [s1, s2])
    assert len(uncovered) == 1
    assert uncovered[0].title == "Story Two"


@pytest.mark.asyncio
async def test_news_engine_process_and_publish(test_session, monkeypatch):
    story = NewsStory(
        title="Real Madrid target new right back in January",
        summary="Reports suggest scouting department is active.",
        link="https://example.com/news/rb",
        source="Football España",
    )

    mock_gemini = MagicMock()
    mock_gen_res = MagicMock()
    mock_gen_res.text = "Reports saying we're finally looking at right backs? Tears in my eyes. 🤍 #HalaMadrid"
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(return_value=mock_gen_res)
    mock_gemini._get_client.return_value = mock_client
    mock_gemini.model = "gemini-3.5-flash-lite"

    mock_fb = MagicMock()
    mock_fb.publish_text = AsyncMock(return_value={"id": "fb_news_test_123", "permalink_url": "https://fb.com/123"})
    mock_fb.publish_photo = AsyncMock(return_value={"id": "fb_news_test_123", "permalink_url": "https://fb.com/123"})

    # Patch fetch_latest_news to return our mock story
    async def mock_fetch():
        return [story]

    monkeypatch.setattr("app.services.news_engine.fetch_latest_news", mock_fetch)

    mock_bot_app = MagicMock()
    mock_bot_app.bot.send_message = AsyncMock()
    mock_bot_app.bot.send_photo = AsyncMock()

    engine = NewsEngine(gemini_client=mock_gemini, fb_client=mock_fb)
    post_record = await engine.process_and_publish_next_breaking_story(test_session, bot_app=mock_bot_app)

    assert post_record is not None
    assert post_record.fb_post_id == "fb_news_test_123"
    assert "Tears in my eyes" in post_record.message

    # Verify audit log entry
    res = await test_session.execute(
        select(AuditLogModel).where(AuditLogModel.entity_id == story.story_id)
    )
    audit = res.scalars().first()
    assert audit is not None
    assert audit.action == "published"
