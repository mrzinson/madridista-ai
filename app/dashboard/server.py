"""FastAPI backend server for Madridista AI Telegram Mini App / Web Dashboard."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select

from app.clients.facebook import FacebookClient
from app.config import settings
from app.db.models import CommentModel, DraftModel, PostModel, ReplyModel, SettingsModel
from app.db.session import get_session
from app.logging_conf import get_logger

logger = get_logger("madridista.dashboard")

dashboard_app = FastAPI(
    title="Madridista AI Dashboard",
    description="Real-time control and analytics dashboard for Madridista AI Facebook Page",
    version="1.0.0",
)

dashboard_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMPLATES_DIR = Path(__file__).parent / "templates"


@dashboard_app.get("/health")
async def health_check() -> dict[str, str]:
    """Fast healthcheck endpoint for Render / uptime monitors."""
    return {"status": "ok", "service": "madridista-ai"}


@dashboard_app.get("/", response_class=HTMLResponse)
async def serve_dashboard() -> str:
    """Serve the main Telegram WebApp HTML dashboard."""
    html_file = TEMPLATES_DIR / "index.html"
    if html_file.exists():
        return html_file.read_text(encoding="utf-8")
    return "<h1>Madridista AI Dashboard template not found</h1>"


@dashboard_app.get("/api/stats")
async def get_dashboard_stats() -> dict[str, Any]:
    """Provide real-time statistics combining Facebook Graph API and internal DB."""
    fb = FacebookClient()

    # 1. Fetch live Facebook Page stats & recent posts insights
    page_overview = await fb.get_page_overview()
    recent_posts = await fb.get_recent_posts_insights(limit=6)

    # 2. Query local database counts
    async with get_session() as session:
        # Settings state
        s_res = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
        sys_settings = s_res.scalar_one_or_none()
        paused = sys_settings.paused if sys_settings else False
        killed = sys_settings.killed if sys_settings else False

        # Post counts
        pub_res = await session.execute(select(func.count()).select_from(PostModel))
        total_published = pub_res.scalar_one()

        # Comment & Auto-reply counts
        c_res = await session.execute(select(func.count()).select_from(CommentModel))
        total_comments = c_res.scalar_one()

        rep_res = await session.execute(
            select(func.count()).select_from(ReplyModel).where(ReplyModel.state == "PUBLISHED")
        )
        total_replied = rep_res.scalar_one()

        drafts_res = await session.execute(select(func.count()).select_from(DraftModel))
        total_drafts = drafts_res.scalar_one()

    # Calculate engagement totals from recent posts
    total_reactions = sum(p.get("reactions_count", 0) for p in recent_posts)
    total_post_comments = sum(p.get("comments_count", 0) for p in recent_posts)
    total_shares = sum(p.get("shares_count", 0) for p in recent_posts)

    return {
        "status": "online",
        "system": {
            "paused": paused,
            "killed": killed,
            "dry_run": settings.dry_run,
            "polling_interval_sec": settings.limits.comment_poll_seconds,
            "auto_reply_mode": settings.auto_reply_mode,
            "creator": "Hamze Zinson (@hamzezinson1)",
            "bot_name": "Madridista AI v1.0",
        },
        "page": {
            "name": page_overview.get("name", "Madridista AI"),
            "followers": page_overview.get("followers_count", 0),
            "fans": page_overview.get("fan_count", 0),
            "link": page_overview.get("link", f"https://www.facebook.com/{settings.fb_page_id}"),
        },
        "metrics": {
            "total_posts_published": total_published,
            "total_comments_detected": total_comments,
            "total_ai_replies": total_replied,
            "total_drafts": total_drafts,
            "recent_reactions": total_reactions,
            "recent_comments": total_post_comments,
            "recent_shares": total_shares,
        },
        "recent_posts": recent_posts,
    }


@dashboard_app.post("/api/action/post_now")
async def action_post_now() -> dict[str, Any]:
    """Trigger an autonomous high-engagement post with quote card & story."""
    try:
        from app.services.content_engine import ContentEngine
        from app.services.facts import FactsService
        from app.services.image_branding import generate_branded_quote_card
        import json

        async with get_session() as session:
            facts_svc = FactsService()
            facts = await facts_svc.build_facts_packet(session)
            engine = ContentEngine()
            draft = await engine.generate_draft(
                session, post_type="ENGAGEMENT", facts=facts, run_llm_verifier=False
            )

            variants_data = json.loads(draft.variants_json or "{}")
            chosen_text = variants_data.get("A", {}).get("post_text") or "Hala Madrid y nada más! 👑"

            card_img = generate_branded_quote_card(quote_text=chosen_text, headline="MADRIDISTA TAKE")

            fb = FacebookClient()
            pub_res = await fb.publish_photo(caption=chosen_text, image_path=card_img)
            try:
                await fb.publish_story(image_path=card_img)
            except Exception:
                pass

            post_id = str(pub_res.get("id") or pub_res.get("post_id") or "fb_post")
            permalink = pub_res.get("permalink_url") or f"https://www.facebook.com/{post_id}"

            draft.chosen_variant = "A"
            draft.chosen_text = chosen_text
            draft.media_path = str(card_img)
            draft.state = "PUBLISHED"

            post_rec = PostModel(
                draft_id=draft.id,
                fb_post_id=post_id,
                permalink=permalink,
                message=chosen_text,
                media_path=str(card_img),
                published_at=datetime.now(timezone.utc),
            )
            session.add(post_rec)
            await session.commit()

        return {"success": True, "message": "Post successfully published to Feed & Story!", "permalink": permalink}
    except Exception as exc:
        logger.error("Dashboard action_post_now failed", error=str(exc))
        return {"success": False, "error": str(exc)}


@dashboard_app.post("/api/action/check_news")
async def action_check_news() -> dict[str, Any]:
    """Trigger real-time breaking news scan and reaction."""
    try:
        from app.services.news_engine import NewsEngine
        engine = NewsEngine()
        async with get_session() as session:
            post_rec = await engine.process_and_publish_next_breaking_story(session)

        if post_rec:
            return {"success": True, "published": True, "message": "Breaking news published!", "permalink": post_rec.permalink}
        return {"success": True, "published": False, "message": "No new breaking stories found at this moment."}
    except Exception as exc:
        logger.error("Dashboard action_check_news failed", error=str(exc))
        return {"success": False, "error": str(exc)}


@dashboard_app.post("/api/action/check_comments")
async def action_check_comments() -> dict[str, Any]:
    """Trigger instant check of all recent posts for comments and auto-reply."""
    try:
        from app.services.replies import RepliesService
        svc = RepliesService()
        async with get_session() as session:
            replies = await svc.poll_all_recent_posts(session)

        return {"success": True, "replies_count": len(replies), "message": f"{len(replies)} comments processed & replied!"}
    except Exception as exc:
        logger.error("Dashboard action_check_comments failed", error=str(exc))
        return {"success": False, "error": str(exc)}


@dashboard_app.post("/api/action/toggle_pause")
async def action_toggle_pause() -> dict[str, Any]:
    """Toggle system paused status."""
    try:
        async with get_session() as session:
            res = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
            row = res.scalar_one_or_none()
            if not row:
                row = SettingsModel(id=1, paused=False, killed=False)
                session.add(row)
            row.paused = not row.paused
            new_state = row.paused
            await session.commit()
        return {"success": True, "paused": new_state}
    except Exception as exc:
        logger.error("Dashboard action_toggle_pause failed", error=str(exc))
        return {"success": False, "error": str(exc)}
