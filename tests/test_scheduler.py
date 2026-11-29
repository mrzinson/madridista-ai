"""Tests for APScheduler background tasks, quiet hours, rate limit guards,
scheduled draft publishing, and match triggers.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo
import json
import pytest
from sqlalchemy import select

from app.clients.gemini import (
    DraftVariant,
    GeneratedVariantsResponse,
    VerifierResponse,
)
from app.config import settings
from app.db.models import DraftModel, MatchModel, PostModel, SettingsModel
from app.services.content import ContentEngine
from app.services.facts import FactsPacket, MatchFact
from app.services.scheduler import (
    MadridistaScheduler,
    can_publish_new_post,
    check_and_publish_scheduled_drafts,
    check_and_trigger_match_drafts,
    is_in_quiet_hours,
)


def test_is_in_quiet_hours():
    """Verify quiet hours: 23:00 to 07:00 Madrid time."""
    tz = ZoneInfo("Europe/Madrid")

    # 02:00 in Madrid -> quiet
    t_quiet = datetime(2026, 11, 28, 2, 0, tzinfo=tz)
    assert is_in_quiet_hours(t_quiet) is True

    # 23:30 in Madrid -> quiet
    t_late = datetime(2026, 11, 28, 23, 30, tzinfo=tz)
    assert is_in_quiet_hours(t_late) is True

    # 06:59 in Madrid -> quiet
    t_early = datetime(2026, 11, 28, 6, 59, tzinfo=tz)
    assert is_in_quiet_hours(t_early) is True

    # 12:00 in Madrid -> active (not quiet)
    t_day = datetime(2026, 11, 28, 12, 0, tzinfo=tz)
    assert is_in_quiet_hours(t_day) is False

    # 20:00 in Madrid -> active (not quiet)
    t_evening = datetime(2026, 11, 28, 20, 0, tzinfo=tz)
    assert is_in_quiet_hours(t_evening) is False


@pytest.mark.asyncio
async def test_can_publish_new_post_kill_switch_and_pause(test_session):
    """Verify posting is blocked when killed=True or paused=True."""
    setting = (await test_session.execute(select(SettingsModel))).scalars().first()
    if not setting:
        setting = SettingsModel(id=1, killed=False, paused=False)
        test_session.add(setting)
        await test_session.commit()

    # Normal state
    setting.killed = False
    setting.paused = False
    await test_session.commit()
    ok, _ = await can_publish_new_post(test_session)
    assert ok is True

    # Paused
    setting.paused = True
    await test_session.commit()
    ok_pause, reason_pause = await can_publish_new_post(test_session)
    assert ok_pause is False
    assert "paused" in reason_pause.lower()

    # Killed
    setting.killed = True
    await test_session.commit()
    ok_kill, reason_kill = await can_publish_new_post(test_session)
    assert ok_kill is False
    assert "kill" in reason_kill.lower()


@pytest.mark.asyncio
async def test_can_publish_new_post_daily_cap_and_min_gap(test_session):
    """Verify daily cap (max 4 posts/day) and minimum spacing gap (min 90 mins)."""
    now = datetime.now(timezone.utc)

    # 1. Test minimum gap: latest post published 30 mins ago (< 90m)
    p1 = PostModel(
        fb_post_id="p_gap_1",
        message="Post 1",
        published_at=now - timedelta(minutes=30),
    )
    test_session.add(p1)
    await test_session.commit()

    ok_gap, reason_gap = await can_publish_new_post(test_session)
    assert ok_gap is False
    assert "minimum gap" in reason_gap.lower()

    # 2. Update p1 to 100 mins ago (>= 90m) -> should be allowed
    p1.published_at = now - timedelta(minutes=100)
    await test_session.commit()
    ok_gap_pass, _ = await can_publish_new_post(test_session)
    assert ok_gap_pass is True

    # 3. Add 3 more posts today (total 4) -> daily cap reached
    for i in range(2, 5):
        p = PostModel(
            fb_post_id=f"p_cap_{i}",
            message=f"Post {i}",
            published_at=now - timedelta(hours=i * 2),
        )
        test_session.add(p)
    await test_session.commit()

    ok_cap, reason_cap = await can_publish_new_post(test_session)
    assert ok_cap is False
    assert "daily post cap" in reason_cap.lower()


@pytest.mark.asyncio
async def test_check_and_publish_scheduled_drafts(test_session, monkeypatch):
    """Verify drafts in state=SCHEDULED whose target time has arrived get published."""
    monkeypatch.setattr("app.config.settings.dry_run", True)
    now = datetime.now(timezone.utc)

    # Clean settings & posts to allow publishing
    setting = (await test_session.execute(select(SettingsModel))).scalars().first()
    if setting:
        setting.killed = False
        setting.paused = False
        await test_session.commit()

    draft = DraftModel(
        post_type="FULL_TIME",
        state="SCHEDULED",
        chosen_variant="A",
        chosen_text="Scheduled victory post! 🤍",
        scheduled_at=now - timedelta(minutes=2),  # Target time has passed
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    # Mock Telegram bot
    mock_bot_app = MagicMock()
    mock_bot_app.bot.send_message = AsyncMock()

    published_ids = await check_and_publish_scheduled_drafts(test_session, bot_app=mock_bot_app)
    assert draft.id in published_ids

    await test_session.refresh(draft)
    assert draft.state == "PUBLISHED"

    # Check post record created
    post_res = await test_session.execute(select(PostModel).where(PostModel.draft_id == draft.id))
    post = post_res.scalars().first()
    assert post is not None
    assert "Scheduled victory post!" in post.message


@pytest.mark.asyncio
async def test_check_and_trigger_match_drafts(test_session):
    """Verify PRE_MATCH trigger (~3h before) and FULL_TIME trigger (~1h after)."""
    now = datetime.now(timezone.utc)

    # Match 1: 3 hours in future -> PRE_MATCH trigger
    m_future = MatchModel(
        id=701,
        competition_code="PD",
        competition_name="La Liga",
        home_team="Real Madrid",
        away_team="Celta Vigo",
        utc_date=now + timedelta(hours=3),
        status="SCHEDULED",
    )
    # Match 2: 1 hour in past -> FULL_TIME trigger
    m_past = MatchModel(
        id=702,
        competition_code="PD",
        competition_name="La Liga",
        home_team="Real Madrid",
        away_team="Getafe",
        home_score=3,
        away_score=1,
        utc_date=now - timedelta(hours=1),
        status="FINISHED",
    )
    test_session.add_all([m_future, m_past])
    await test_session.commit()

    # Mock Gemini generating clean drafts
    variants = GeneratedVariantsResponse(
        A=DraftVariant(post_text="Clean scheduled draft variant A 🤍"),
        B=DraftVariant(post_text="Clean scheduled draft variant B 👑"),
        C=DraftVariant(post_text="Clean scheduled draft variant C 🔥"),
    )
    mock_gemini = MagicMock()
    mock_gemini.generate_variants = AsyncMock(return_value=(variants, []))
    mock_gemini.verify_claims = AsyncMock(return_value=VerifierResponse(supported=True))

    engine = ContentEngine(gemini_client=mock_gemini)
    mock_bot = MagicMock()
    mock_bot.bot.send_message = AsyncMock()

    draft_ids = await check_and_trigger_match_drafts(
        test_session,
        bot_app=mock_bot,
        content_engine=engine,
    )
    assert len(draft_ids) == 2

    # Verify duplicate prevention: running again should create 0 new drafts
    draft_ids_2 = await check_and_trigger_match_drafts(
        test_session,
        bot_app=mock_bot,
        content_engine=engine,
    )
    assert len(draft_ids_2) == 0


@pytest.mark.asyncio
async def test_madridista_scheduler_job_registration():
    """Verify all 6 core background jobs are registered with proper triggers."""
    scheduler = MadridistaScheduler()
    jobs = scheduler.get_jobs_status()
    job_ids = [j["id"] for j in jobs]

    assert "sync_matches" in job_ids
    assert "match_triggers" in job_ids
    assert "publish_scheduled" in job_ids
    assert "poll_comments" in job_ids
    assert "weekly_table" in job_ids
    assert "nightly_backup" in job_ids

    # Start and shutdown
    scheduler.start()
    assert scheduler.scheduler.running is True
    scheduler.shutdown(wait=False)
    import asyncio
    await asyncio.sleep(0.05)
    assert scheduler.scheduler.running is False
