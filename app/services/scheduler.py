"""APScheduler integration for automated match syncing, pre/post match drafts,
comment polling, scheduled draft publishing, rate limit guards, and nightly DB backups.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram.constants import ParseMode

from app.clients.facebook import FacebookClient
from app.clients.footballdata import FootballDataClient
from app.clients.gemini import GeminiClient
from app.config import settings
from app.db.models import AuditLogModel, DraftModel, MatchModel, PostModel, SettingsModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.services.content import ContentEngine
from app.services.facts import FactsService
from app.services.replies import RepliesService, send_reply_draft_to_owner
from app.telegram_bot.handlers.approval import send_draft_to_owner

logger = get_logger("madridista.services.scheduler")


def is_in_quiet_hours(
    dt: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> bool:
    """Check if the given time falls within configured quiet hours (e.g. 23:00 - 07:00)."""
    tz_str = tz_name or settings.schedule.owner_timezone
    try:
        tz = ZoneInfo(tz_str)
    except Exception:
        tz = timezone.utc

    current_dt = (dt or datetime.now(timezone.utc)).astimezone(tz)
    hour = current_dt.hour

    start = settings.schedule.quiet_hours_start
    end = settings.schedule.quiet_hours_end

    if start > end:
        # Crosses midnight (e.g. 23:00 to 07:00)
        return hour >= start or hour < end
    return start <= hour < end


async def can_publish_new_post(session: AsyncSession) -> tuple[bool, str]:
    """Verify that publishing a new post complies with kill switch, pause state,

    daily post caps, and minimum spacing gaps.
    """
    # 1. Kill switch / Pause check
    s_res = await session.execute(select(SettingsModel))
    current_settings = s_res.scalars().first()
    if current_settings:
        if current_settings.killed:
            return False, "Kill switch is active (/kill)"
        if current_settings.paused:
            return False, "System is paused (/pause)"

    now = datetime.now(timezone.utc)

    # 2. Daily post cap check (e.g. max 4 posts in last 24h)
    day_ago = now - timedelta(hours=24)
    posts_today_res = await session.execute(
        select(PostModel).where(PostModel.published_at >= day_ago)
    )
    posts_today = posts_today_res.scalars().all()
    max_daily = settings.limits.max_posts_per_day
    if len(posts_today) >= max_daily:
        return False, f"Daily post cap reached ({len(posts_today)}/{max_daily})"

    # 3. Minimum spacing gap (e.g. at least 90 minutes since last post)
    latest_post_res = await session.execute(
        select(PostModel).order_by(desc(PostModel.published_at)).limit(1)
    )
    latest_post = latest_post_res.scalars().first()
    if latest_post and latest_post.published_at:
        pub_at = latest_post.published_at
        if pub_at.tzinfo is None:
            pub_at = pub_at.replace(tzinfo=timezone.utc)
        elapsed = (now - pub_at).total_seconds() / 60
        min_gap = settings.limits.min_gap_minutes
        if elapsed < min_gap:
            return False, f"Minimum gap not elapsed ({int(elapsed)}m < {min_gap}m)"

    return True, "OK"


async def check_and_publish_scheduled_drafts(
    session: AsyncSession,
    bot_app: Optional[Any] = None,
) -> list[int]:
    """Inspect the database for SCHEDULED drafts whose target time has arrived and publish them."""
    now = datetime.now(timezone.utc)
    res = await session.execute(
        select(DraftModel).where(
            DraftModel.state == "SCHEDULED",
            DraftModel.scheduled_at <= now,
        )
    )
    scheduled_drafts = res.scalars().all()
    published_ids: list[int] = []

    for draft in scheduled_drafts:
        can_pub, reason = await can_publish_new_post(session)
        if not can_pub:
            logger.info("Scheduled draft publish postponed", draft_id=draft.id, reason=reason)
            continue

        chosen_text = draft.chosen_text or ""
        fb_client = FacebookClient()

        # Feed post = TEXT ONLY. Generate branded card for Story ONLY.
        card_img_path = None
        try:
            from app.services.image_branding import generate_branded_quote_card
            card_img_path = generate_branded_quote_card(quote_text=chosen_text, headline="MADRIDISTA TAKE")
        except Exception as card_err:
            logger.warning("Failed to generate quote card for story on scheduled draft", error=str(card_err))

        try:
            # Feed: always text-only
            pub_res = await fb_client.publish_text(message=chosen_text)
            # Story: branded image only
            if card_img_path and Path(card_img_path).exists():
                try:
                    await fb_client.publish_story(image_path=card_img_path)
                    logger.info("Scheduled draft also published branded image to Facebook Story")
                except Exception as story_err:
                    logger.warning("Scheduled draft Facebook Story failed", error=str(story_err))
        except Exception as exc:
            logger.error("Failed to publish scheduled draft", draft_id=draft.id, error=str(exc))
            continue

        post_id = str(pub_res.get("id") or pub_res.get("post_id") or f"fb_{draft.id}")
        permalink = pub_res.get("permalink_url") or f"https://www.facebook.com/{post_id}"

        post_record = PostModel(
            draft_id=draft.id,
            fb_post_id=post_id,
            permalink=permalink,
            message=chosen_text,
            media_path=None,  # Feed post is text-only; image only goes to Story
            published_at=now,
        )
        session.add(post_record)
        draft.state = "PUBLISHED"

        audit_action = "published_dry_run" if settings.dry_run else "published"
        log = AuditLogModel(
            entity_type="draft",
            entity_id=str(draft.id),
            action=audit_action,
            previous_state="SCHEDULED",
            new_state="PUBLISHED",
            details=f"fb_post_id={post_id}",
        )
        session.add(log)
        published_ids.append(draft.id)

        # Notify owner via Telegram if bot_app provided
        if bot_app is not None and settings.owner_chat_id:
            try:
                from app.telegram_bot.i18n import t
                msg = t("published_success", "so", permalink=permalink)
                await bot_app.bot.send_message(chat_id=settings.owner_chat_id, text=msg)
            except Exception as notify_exc:
                logger.warning("Failed to notify owner of scheduled publish", error=str(notify_exc))

    if published_ids:
        await session.commit()
        logger.info("Published scheduled drafts", draft_ids=published_ids)

    return published_ids


async def check_and_trigger_match_drafts(
    session: AsyncSession,
    bot_app: Optional[Any] = None,
    content_engine: Optional[ContentEngine] = None,
    facts_service: Optional[FactsService] = None,
) -> list[int]:
    """Scan match schedule and trigger PRE_MATCH, FULL_TIME, and NEXT_DAY drafts."""
    engine = content_engine or ContentEngine()
    facts_svc = facts_service or FactsService()

    now = datetime.now(timezone.utc)
    res = await session.execute(
        select(MatchModel).order_by(MatchModel.utc_date.asc())
    )
    matches = res.scalars().all()
    created_draft_ids: list[int] = []

    # Get all existing drafts to prevent duplicates for the same match & post_type
    existing_drafts_res = await session.execute(select(DraftModel))
    existing_drafts = list(existing_drafts_res.scalars().all())

    def has_draft_for_match(post_type: str, match_id: int) -> bool:
        for d in existing_drafts:
            if d.post_type == post_type and d.facts_json:
                if f'"match_id":{match_id}' in d.facts_json or f'"match_id": {match_id}' in d.facts_json:
                    return True
        return False

    for m in matches:
        if not m.utc_date:
            continue
        m_dt = m.utc_date if m.utc_date.tzinfo else m.utc_date.replace(tzinfo=timezone.utc)

        # 1. PRE-MATCH TRIGGER: between 2.5 and 3.5 hours before kickoff
        hours_until = (m_dt - now).total_seconds() / 3600
        if 2.5 <= hours_until <= 3.5 and m.status in ("SCHEDULED", "TIMED"):
            if not has_draft_for_match("PRE_MATCH", m.id):
                logger.info("Triggering PRE_MATCH draft", match_id=m.id, hours_until=hours_until)
                facts_pkt = await facts_svc.build_facts_packet(session, match_id=m.id)
                draft = await engine.generate_draft(session, post_type="PRE_MATCH", facts=facts_pkt)
                created_draft_ids.append(draft.id)
                existing_drafts.append(draft)
                if bot_app is not None and settings.owner_chat_id:
                    await send_draft_to_owner(bot_app, draft.id, owner_chat_id=settings.owner_chat_id)

        # 2. FULL-TIME TRIGGER: finished within the last 3 hours
        hours_since = (now - m_dt).total_seconds() / 3600
        if m.status in ("FINISHED", "COMPLETED") and 0.05 <= hours_since <= 3.0:
            if not has_draft_for_match("FULL_TIME", m.id):
                logger.info("Triggering FULL_TIME draft", match_id=m.id, hours_since=hours_since)
                facts_pkt = await facts_svc.build_facts_packet(session, match_id=m.id)
                draft = await engine.generate_draft(session, post_type="FULL_TIME", facts=facts_pkt)
                created_draft_ids.append(draft.id)
                existing_drafts.append(draft)
                if bot_app is not None and settings.owner_chat_id:
                    await send_draft_to_owner(bot_app, draft.id, owner_chat_id=settings.owner_chat_id)

    if created_draft_ids:
        await session.commit()
    return created_draft_ids


async def trigger_table_snapshot_draft(
    session: AsyncSession,
    bot_app: Optional[Any] = None,
    content_engine: Optional[ContentEngine] = None,
    facts_service: Optional[FactsService] = None,
) -> Optional[int]:
    """Weekly table snapshot generation (Mondays 09:00 AM Europe/Madrid)."""
    engine = content_engine or ContentEngine()
    facts_svc = facts_service or FactsService()

    logger.info("Triggering weekly TABLE_SNAPSHOT draft")
    facts_pkt = await facts_svc.build_facts_packet(session)
    draft = await engine.generate_draft(session, post_type="TABLE_SNAPSHOT", facts=facts_pkt)

    if bot_app is not None and settings.owner_chat_id:
        await send_draft_to_owner(bot_app, draft.id, owner_chat_id=settings.owner_chat_id)

    return draft.id


class MadridistaScheduler:
    """Coordinates all recurring background cron jobs and polling loops."""

    def __init__(self, bot_app: Optional[Any] = None) -> None:
        self.bot_app = bot_app
        tz = ZoneInfo(settings.schedule.owner_timezone)
        self.scheduler = AsyncIOScheduler(timezone=tz)
        self._setup_jobs()

    def _setup_jobs(self) -> None:
        """Register all scheduled tasks with APScheduler."""
        # 1. Match sync job: every 6 hours
        self.scheduler.add_job(
            self._job_sync_matches,
            trigger=IntervalTrigger(hours=6),
            id="sync_matches",
            name="Sync team matches from football-data",
            replace_existing=True,
        )

        # 2. Check match triggers: every 10 minutes
        self.scheduler.add_job(
            self._job_check_match_triggers,
            trigger=IntervalTrigger(minutes=10),
            id="match_triggers",
            name="Check pre-match and full-time draft triggers",
            replace_existing=True,
        )

        # 3. Scheduled drafts publisher: every 1 minute
        self.scheduler.add_job(
            self._job_publish_scheduled,
            trigger=IntervalTrigger(minutes=1),
            id="publish_scheduled",
            name="Publish due scheduled drafts",
            replace_existing=True,
        )

        # 4. Comment poller: every comment_poll_seconds (30s) for instant real-time auto-replies
        poll_sec = settings.limits.comment_poll_seconds
        self.scheduler.add_job(
            self._job_poll_comments,
            trigger=IntervalTrigger(seconds=poll_sec),
            id="poll_comments",
            name="Poll Facebook comments and auto-reply instantly",
            replace_existing=True,
        )

        # 5. Table snapshot: Monday at 09:00 AM Europe/Madrid
        self.scheduler.add_job(
            self._job_table_snapshot,
            trigger=CronTrigger(day_of_week="mon", hour=9, minute=0),
            id="weekly_table",
            name="Weekly La Liga table snapshot",
            replace_existing=True,
        )

        # 6. Nightly SQLite database backup: daily at 03:00 AM Europe/Madrid
        self.scheduler.add_job(
            self._job_nightly_backup,
            trigger=CronTrigger(hour=3, minute=0),
            id="nightly_backup",
            name="Nightly SQLite VACUUM backup",
            replace_existing=True,
        )

        # 7. Daily Autonomous Posts: 2x per day (11:30 and 18:30 Europe/Madrid = 1:30 PM & 8:30 PM EAT)
        self.scheduler.add_job(
            self._job_daily_auto_post,
            trigger=CronTrigger(hour=11, minute=30),
            id="daily_auto_post_lunch",
            name="Daily Autonomous Post (Lunch EAT)",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._job_daily_auto_post,
            trigger=CronTrigger(hour=18, minute=30),
            id="daily_auto_post_evening",
            name="Daily Autonomous Post (Evening EAT)",
            replace_existing=True,
        )

        # 8. Real Madrid Viral News & Rumors Checker: every 3 hours
        self.scheduler.add_job(
            self._job_check_viral_news,
            trigger=IntervalTrigger(hours=3),
            id="viral_news_check",
            name="Check breaking Real Madrid news and publish reaction",
            replace_existing=True,
        )

    async def _job_sync_matches(self) -> None:
        logger.info("Scheduler: Running match sync job")
        try:
            async with get_session() as session:
                svc = FactsService()
                await svc.sync_team_matches(session)
        except Exception as exc:
            logger.error("Scheduler: Match sync failed", error=str(exc))

    async def _job_check_match_triggers(self) -> None:
        if is_in_quiet_hours():
            logger.debug("Scheduler: In quiet hours; skipping match draft check")
            return
        try:
            async with get_session() as session:
                await check_and_trigger_match_drafts(session, bot_app=self.bot_app)
        except Exception as exc:
            logger.error("Scheduler: Match draft check failed", error=str(exc))

    async def _job_publish_scheduled(self) -> None:
        try:
            async with get_session() as session:
                await check_and_publish_scheduled_drafts(session, bot_app=self.bot_app)
        except Exception as exc:
            logger.error("Scheduler: Scheduled publish failed", error=str(exc))

    async def _job_poll_comments(self) -> None:
        try:
            async with get_session() as session:
                svc = RepliesService()
                replies = await svc.poll_all_recent_posts(session)
                if replies and self.bot_app is not None and settings.owner_chat_id:
                    for rep in replies:
                        await send_reply_draft_to_owner(
                            app=self.bot_app,
                            reply_id=rep.id,
                            session=session,
                            owner_chat_id=settings.owner_chat_id,
                        )
        except Exception as exc:
            logger.error("Scheduler: Comment polling failed", error=str(exc))

    async def _job_table_snapshot(self) -> None:
        try:
            async with get_session() as session:
                await trigger_table_snapshot_draft(session, bot_app=self.bot_app)
        except Exception as exc:
            logger.error("Scheduler: Table snapshot failed", error=str(exc))

    async def _job_nightly_backup(self) -> None:
        try:
            from scripts.backup_db import backup_sqlite
            backup_path = await backup_sqlite()
            logger.info("Scheduler: Nightly DB backup finished", path=str(backup_path))
        except Exception as exc:
            logger.error("Scheduler: Nightly backup failed", error=str(exc))

    async def _job_daily_auto_post(self) -> None:
        """Automatically generate, publish, and notify for daily content (no approval needed)."""
        try:
            import random
            from app.clients.facebook import FacebookClient
            from app.db.models import PostModel, SettingsModel

            async with get_session() as session:
                # Check system kill / pause switches
                s_res = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
                s_row = s_res.scalar_one_or_none()
                if s_row and (s_row.killed or s_row.paused):
                    logger.info("Scheduler: Daily auto-post skipped because system is killed or paused")
                    return

                # Also enforce daily cap and minimum spacing gap
                can_pub, reason = await can_publish_new_post(session)
                if not can_pub:
                    logger.info("Scheduler: Daily auto-post skipped by rate guard", reason=reason)
                    return

                facts_svc = FactsService()
                facts_pkt = await facts_svc.build_facts_packet(session)

                engine = ContentEngine()
                draft = await engine.generate_draft(
                    session,
                    post_type="ENGAGEMENT",
                    facts=facts_pkt,
                    run_llm_verifier=False,
                )

                # Pick variant randomly among A, B, C for variety
                variants_data = json.loads(draft.variants_json or "{}")
                var_key = random.choice(["A", "B", "C"]) if variants_data else "A"
                chosen_text = variants_data.get(var_key, {}).get("post_text") or ""
                if not chosen_text:
                    logger.warning("Scheduler: Daily auto-post found empty text, skipping")
                    return

                # Decide whether to attach a genuine visual meme/AI image (~35% of the time, not every time)
                is_meme_post = random.random() < 0.35
                meme_img = None
                card_img = None
                fb = FacebookClient()

                if is_meme_post:
                    try:
                        from app.services.visual_meme import obtain_visual_meme
                        visual_res = await obtain_visual_meme(session=session, topic=chosen_text, mode="auto")
                        if visual_res and visual_res.image_path.exists():
                            meme_img = visual_res.image_path
                            # If fetched from social media, analyze with Gemini Vision so post text matches the meme!
                            if visual_res.source == "social_meme":
                                try:
                                    v_resp, _ = await GeminiClient().generate_image_post_variants(
                                        image_path=meme_img,
                                        user_instruction=f"Meme title: {visual_res.title}",
                                    )
                                    chosen_text = v_resp.A.post_text or chosen_text
                                except Exception as vis_err:
                                    logger.debug("Vision captioning on auto-meme skipped", error=str(vis_err))
                    except Exception as visual_err:
                        logger.warning("Visual meme fetch/generation failed, falling back to meme card", error=str(visual_err))

                    if meme_img is None:
                        try:
                            from app.services.image_branding import generate_branded_meme_card
                            meme_img = generate_branded_meme_card(
                                quote_text=chosen_text,
                                headline="REAL MADRID BANTER",
                                tagline="MEME OF THE DAY 🤫",
                            )
                        except Exception as meme_err:
                            logger.warning("Failed to generate meme card for auto-post", error=str(meme_err))

                if meme_img and Path(meme_img).exists():
                    # Post with Meme Image to Feed AND Story!
                    pub_res = await fb.publish_photo(caption=chosen_text, image_path=meme_img)
                    media_path = str(meme_img)
                    try:
                        await fb.publish_story(image_path=meme_img)
                        logger.info("Daily auto-post published branded meme image to Facebook Feed & Story")
                    except Exception as story_err:
                        logger.warning("Daily auto-post meme Story failed", error=str(story_err))
                else:
                    # Clean text-only post to Feed (~65% of the time); Story gets quote card
                    try:
                        from app.services.image_branding import generate_branded_quote_card
                        card_img = generate_branded_quote_card(
                            quote_text=chosen_text,
                            headline="REAL MADRID TAKE",
                        )
                    except Exception as img_err:
                        logger.warning("Failed to generate quote card, falling back to text", error=str(img_err))

                    pub_res = await fb.publish_text(message=chosen_text)
                    media_path = None

                    if card_img and Path(card_img).exists():
                        try:
                            await fb.publish_story(image_path=card_img)
                            logger.info("Daily auto-post also published branded image to Facebook Story")
                        except Exception as story_err:
                            logger.warning("Daily auto-post Facebook Story failed", error=str(story_err))

                post_id = str(pub_res.get("post_id") or pub_res.get("id") or f"fb_{draft.id}")
                permalink = pub_res.get("permalink_url") or f"https://www.facebook.com/{post_id}"

                # Update database record
                draft.chosen_variant = var_key
                draft.chosen_text = chosen_text
                draft.media_path = media_path
                draft.state = "PUBLISHED"
                post_record = PostModel(
                    draft_id=draft.id,
                    fb_post_id=post_id,
                    permalink=permalink,
                    message=chosen_text,
                    media_path=media_path,
                    published_at=datetime.now(timezone.utc),
                )
                session.add(post_record)
                await session.commit()

                notify_img = meme_img or card_img
                logger.info("Scheduler: Daily auto-post published successfully", post_id=post_id, variant=var_key, has_image=bool(notify_img))

                # Notify owner on Telegram
                if self.bot_app is not None and settings.owner_chat_id:
                    has_img_tag = " 🖼️ [Sawir Feed + Story]" if meme_img else (" 🖼️ [Sawir Story Kaliya]" if card_img else "")
                    notify_text = (
                        f"🚀 *Qoraal Cusub Ayaa Si Toos Ah Facebook Loogu Daabacay!*{has_img_tag}\n\n"
                        f"🎯 *Nooca:* Variant {var_key}\n\n"
                        f"📝 *Qoraalka:*\n{chosen_text}\n\n"
                        f"🔗 [Ka Eeg Facebook]({permalink})"
                    )
                    try:
                        if notify_img and Path(notify_img).exists():
                            with open(notify_img, "rb") as photo_fh:
                                await self.bot_app.bot.send_photo(
                                    chat_id=settings.owner_chat_id,
                                    photo=photo_fh,
                                    caption=notify_text[:1024],
                                    parse_mode=ParseMode.MARKDOWN,
                                )
                        else:
                            await self.bot_app.bot.send_message(
                                chat_id=settings.owner_chat_id,
                                text=notify_text,
                                parse_mode=ParseMode.MARKDOWN,
                            )
                    except Exception:
                        await self.bot_app.bot.send_message(
                            chat_id=settings.owner_chat_id,
                            text=notify_text,
                        )
        except Exception as exc:
            logger.error("Scheduler: Daily auto-post failed", error=str(exc))

    async def _job_check_viral_news(self) -> None:
        """Periodic check for breaking Real Madrid news/rumors and auto-publish reactions."""
        logger.info("Scheduler: Running viral news check job")
        try:
            async with get_session() as session:
                sett_res = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
                settings_rec = sett_res.scalars().first()
                if settings_rec and (settings_rec.killed or settings_rec.paused):
                    logger.info("Scheduler: Viral news check skipped (bot killed or paused)")
                    return

                from app.services.news_engine import NewsEngine
                engine = NewsEngine()
                await engine.process_and_publish_next_breaking_story(session, bot_app=self.bot_app)
        except Exception as exc:
            logger.error("Scheduler: Viral news check failed", error=str(exc))

    def start(self) -> None:
        """Start the background scheduler."""
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("MadridistaScheduler started with active jobs", count=len(self.scheduler.get_jobs()))

    def shutdown(self, wait: bool = False) -> None:
        """Stop the background scheduler."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=wait)
            logger.info("MadridistaScheduler shut down")

    def get_jobs_status(self) -> list[dict[str, Any]]:
        """Return status and next run times for all registered jobs."""
        status_list = []
        for job in self.scheduler.get_jobs():
            nrt = getattr(job, "next_run_time", None)
            status_list.append({
                "id": job.id,
                "name": job.name,
                "next_run_time": nrt.isoformat() if nrt else None,
            })
        return status_list
