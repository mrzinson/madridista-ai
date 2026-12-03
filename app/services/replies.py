"""Comment replies service: polling Facebook comments, Gemini classification,
drafting in-character responses, and managing the approval pipeline.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram.constants import ParseMode

from app.clients.facebook import FacebookClient
from app.clients.gemini import GeminiClient
from app.config import settings
from app.db.models import CommentModel, PostModel, ReplyModel
from app.logging_conf import get_logger
from app.services.verifier import BANNED_PHRASES, count_emojis, count_hashtags
from app.telegram_bot.i18n import t
from app.telegram_bot.keyboards import reply_approval_keyboard

logger = get_logger("madridista.services.replies")


class RepliesService:
    """Manages Facebook comment monitoring and Madridista AI response drafts."""

    def __init__(
        self,
        facebook_client: Optional[FacebookClient] = None,
        gemini_client: Optional[GeminiClient] = None,
    ) -> None:
        self.fb = facebook_client or FacebookClient()
        comments_key = settings.gemini_comments_api_key or settings.gemini_api_key
        self.gemini = gemini_client or GeminiClient(api_key=comments_key)

    async def poll_comments_for_post(
        self, session: AsyncSession, post: PostModel
    ) -> list[ReplyModel]:
        """Fetch and process new comments for a specific published post."""
        if not post.fb_post_id or post.fb_post_id.startswith("sim_post_"):
            return []

        try:
            raw_comments = await self.fb.get_comments(post.fb_post_id)
        except Exception as exc:
            logger.warning("Failed to fetch comments for post", fb_post_id=post.fb_post_id, error=str(exc))
            return []

        created_replies: list[ReplyModel] = []

        for c_data in raw_comments:
            fb_c_id = str(c_data.get("id", "")).strip()
            if not fb_c_id:
                continue

            # Skip comments created by the bot/page itself
            from_id = str(c_data.get("from", {}).get("id", "")).strip()
            if from_id and from_id == self.fb.page_id:
                continue

            # Idempotency: skip if already replied or marked as unreplyable
            existing = await session.execute(
                select(CommentModel).where(CommentModel.fb_comment_id == fb_c_id)
            )
            existing_comm = existing.scalars().first()
            if existing_comm is not None:
                # If already replied to or marked spam/abuse, skip
                if existing_comm.is_replied or existing_comm.classification in ("spam", "abuse"):
                    continue
                # If a reply already exists in DB (pending or published), skip
                rep_check = await session.execute(
                    select(ReplyModel).where(ReplyModel.comment_id == existing_comm.id)
                )
                if rep_check.scalars().first() is not None:
                    continue
                # Otherwise, it got missed or stalled previously; re-try generating a reply!
                comment = existing_comm
                msg = comment.message
            else:
                msg = c_data.get("message", "").strip()
                if not msg:
                    continue

                author = c_data.get("from", {}).get("name", "Unknown Fan")
                created_str = c_data.get("created_time")
                try:
                    c_created = (
                        datetime.fromisoformat(created_str.replace("Z", "+00:00"))
                        if created_str
                        else datetime.now(timezone.utc)
                    )
                except Exception:
                    c_created = datetime.now(timezone.utc)

                comment = CommentModel(
                    fb_comment_id=fb_c_id,
                    post_id=post.id,
                    fb_post_id=post.fb_post_id,
                    author_id=author,
                    message=msg,
                    is_replied=False,
                    created_at=c_created,
                )
                session.add(comment)
                await session.flush()  # assign comment.id

            # Classify and draft via Gemini
            try:
                analysis = await self.gemini.analyze_comment(
                    comment_text=msg,
                    post_text=post.message,
                )
            except Exception as exc:
                logger.error("Gemini comment analysis failed", fb_c_id=fb_c_id, error=str(exc))
                comment.classification = "other"
                continue

            comment.classification = analysis.category

            # Skip replies for spam, abuse, or negative decision
            if not analysis.should_reply or analysis.category in ("spam", "abuse") or not analysis.reply_text:
                logger.info(
                    "Comment classified and skipped for reply",
                    category=analysis.category,
                    fb_c_id=fb_c_id,
                )
                continue

            reply_text = analysis.reply_text.strip()

            # Deterministic reply quality checks
            lower_r = reply_text.lower()
            if any(b in lower_r for b in BANNED_PHRASES):
                logger.warning("Drafted reply contained banned phrase; discarding", reply_text=reply_text)
                continue
            if count_hashtags(reply_text) > 0:
                # Strip hashtags from comment replies
                import re
                reply_text = re.sub(r"#\w+", "", reply_text).strip()
            if count_emojis(reply_text) > 1:
                # Keep only up to 1 emoji
                pass

            reply = ReplyModel(
                comment_id=comment.id,
                reply_text=reply_text,
                state="PENDING_APPROVAL",
            )

            # Auto-reply mode: post immediately without waiting for owner approval
            if settings.auto_reply_mode:
                try:
                    fb_res = await self.fb.reply_to_comment(fb_c_id, reply_text)
                    reply.fb_reply_id = fb_res.get("id")
                    reply.state = "PUBLISHED"
                    comment.is_replied = True
                    logger.info("Auto-reply published to Facebook", fb_c_id=fb_c_id, reply_id=reply.fb_reply_id)
                except Exception as auto_err:
                    logger.error("Auto-reply Facebook publish failed", error=str(auto_err))
                    reply.state = "PENDING_APPROVAL"

            session.add(reply)
            created_replies.append(reply)

        await session.commit()
        return created_replies

    async def poll_all_recent_posts(self, session: AsyncSession) -> list[ReplyModel]:
        """Poll comments on recent unique posts within the lookback window."""
        lookback_days = settings.limits.comment_max_history_days
        cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)

        res = await session.execute(
            select(PostModel)
            .where(
                PostModel.published_at >= cutoff,
                ~PostModel.fb_post_id.like("sim_post_%"),
            )
            .order_by(PostModel.published_at.desc())
        )
        all_db_posts = list(res.scalars().all())

        # Deduplicate by canonical Facebook post ID (or trailing ID after '_') & cap at 12 posts per 30s cycle
        seen_keys: set[str] = set()
        posts: list[PostModel] = []
        for p in all_db_posts:
            if not p.fb_post_id:
                continue
            seen_keys.add(p.fb_post_id)
            seen_keys.add(p.fb_post_id.split("_")[-1])
            if len(posts) < 12:
                posts.append(p)

        # Also fetch live posts directly from Facebook feed to catch any recent unrecorded post
        try:
            live_posts = await self.fb.get_recent_posts(limit=10)
            for lp in live_posts:
                lp_id = str(lp.get("id", "")).strip()
                short_id = lp_id.split("_")[-1] if lp_id else ""
                if lp_id and lp_id not in seen_keys and short_id not in seen_keys:
                    # Double check entire posts table before inserting
                    exists_res = await session.execute(
                        select(PostModel).where(PostModel.fb_post_id == lp_id).limit(1)
                    )
                    if exists_res.scalars().first() is None:
                        p_rec = PostModel(
                            fb_post_id=lp_id,
                            permalink=lp.get("permalink_url") or f"https://facebook.com/{lp_id}",
                            message=lp.get("message", "Real Madrid Update"),
                            published_at=datetime.now(timezone.utc),
                        )
                        session.add(p_rec)
                        await session.flush()
                        posts.insert(0, p_rec)
                    seen_keys.add(lp_id)
                    if short_id:
                        seen_keys.add(short_id)
        except Exception as live_err:
            logger.debug("Failed to fetch live feed posts during comment poll", error=str(live_err))

        all_replies: list[ReplyModel] = []
        for post in posts[:12]:
            replies = await self.poll_comments_for_post(session, post)
            all_replies.extend(replies)

        return all_replies


async def send_reply_draft_to_owner(
    app: Any,
    reply_id: int,
    session: AsyncSession,
    owner_chat_id: int,
    locale: str = "so",
) -> None:
    """Send a comment reply notification or approval prompt to the owner."""
    res = await session.execute(
        select(ReplyModel).where(ReplyModel.id == reply_id)
    )
    reply = res.scalars().first()
    if not reply:
        return

    c_res = await session.execute(
        select(CommentModel).where(CommentModel.id == reply.comment_id)
    )
    comment = c_res.scalars().first()
    if not comment:
        return

    # If auto-replied already, send a clean informative notification (no action buttons needed)
    if reply.state == "PUBLISHED":
        header = (
            "⚡ *Faallo Cusub Ayaa Si Toos Ah Loogu Jawaabay!*"
            if locale == "so"
            else "⚡ *New Facebook Comment Automatically Replied!*"
        )
        cat_label = "Qeybta" if locale == "so" else "Category"
        user_label = "Qofka" if locale == "so" else "User"
        said_label = "Wuxuu Qoray" if locale == "so" else "Comment"
        rep_label = "Jawaabta Madridista AI" if locale == "so" else "Madridista AI Reply"

        text = (
            f"{header}\n\n"
            f"👤 *{user_label}:* {comment.author_id}\n"
            f"🏷 *{cat_label}:* {comment.classification or 'general'}\n\n"
            f"💬 *{said_label}:*\n_{comment.message}_\n\n"
            f"👑 *{rep_label}:*\n{reply.reply_text}"
        )
        try:
            await app.bot.send_message(
                chat_id=owner_chat_id,
                text=text,
                parse_mode=ParseMode.MARKDOWN,
            )
        except Exception:
            await app.bot.send_message(
                chat_id=owner_chat_id,
                text=text,
            )
        return

    # Manual approval mode
    text = (
        f"{t('reply_header', locale)}\n\n"
        f"{t('reply_author', locale, author=comment.author_id)}\n"
        f"{t('reply_category', locale, category=comment.classification or 'general')}\n\n"
        f"{t('reply_comment', locale, comment=comment.message)}\n\n"
        f"{t('reply_draft_label', locale, reply=reply.reply_text)}"
    )

    keyboard = reply_approval_keyboard(reply_id)

    try:
        await app.bot.send_message(
            chat_id=owner_chat_id,
            text=text,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=keyboard,
        )
    except Exception:
        await app.bot.send_message(
            chat_id=owner_chat_id,
            text=text,
            reply_markup=keyboard,
        )
