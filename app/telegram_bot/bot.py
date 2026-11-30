"""Telegram Bot Application builder, owner-only guard, and handler registration."""

from __future__ import annotations

import json
from typing import Optional

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from app.config import settings
from app.db.models import DraftModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.telegram_bot.handlers.approval import (
    cb_attach_photo,
    cb_back_to_draft,
    cb_cancel_edit,
    cb_confirm_edit,
    cb_edit_start,
    cb_post_now,
    cb_regenerate,
    cb_reject,
    cb_reply_approve,
    cb_reply_edit,
    cb_reply_skip,
    cb_schedule,
    cb_select_variant,
    handle_text_input,
    send_draft_to_owner,
)
from app.telegram_bot.handlers.commands import (
    cb_generate_choice,
    cmd_dashboard,
    cmd_facts,
    cmd_help,
    cmd_idea,
    cmd_kill,
    cmd_lang,
    cmd_news,
    cmd_comments,
    cmd_pause,
    cmd_post,
    cmd_queue,
    cmd_resume,
    cmd_start,
    cmd_stats,
    cmd_status,
    cmd_today,
)
from app.telegram_bot.handlers.match_entry import build_match_conversation_handler
from app.telegram_bot.handlers.photo import handle_document, handle_photo

logger = get_logger("madridista.bot")


async def owner_only_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reject and log all updates not originating from OWNER_CHAT_ID."""
    chat = update.effective_chat
    user = update.effective_user
    chat_id = chat.id if chat else None
    user_id = user.id if user else None

    if settings.owner_chat_id == 0 or chat_id != settings.owner_chat_id:
        logger.warning(
            "Ignored unauthorized Telegram update",
            chat_id=chat_id,
            user_id=user_id,
            username=user.username if user else None,
        )
        raise ApplicationHandlerStop()


async def cmd_stub_draft(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create a stub draft and send it to the owner for testing the approval flow."""
    loc = context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]
    stub_facts = {
        "match": {
            "home_team": "Real Madrid",
            "away_team": "FC Barcelona",
            "competition": "La Liga",
            "home_score": None,
            "away_score": None,
            "status": "SCHEDULED",
        },
        "owner_notes": "Stub test draft for Phase 1 approval flow",
        "scorers_known": False,
    }
    stub_variants = {
        "A": {
            "post_text": "Pre-match mood: calm. Pre-match reality: checking the clock every 4 seconds. Who's winning tonight? 🤍 #HalaMadrid",
            "facts_used": ["Real Madrid vs FC Barcelona", "La Liga"],
            "risk_flags": [],
        },
        "B": {
            "post_text": "Another weekend, another opponent who says they're 'ready' for Real Madrid. Cute. 👑 #ElClasico",
            "facts_used": ["Real Madrid vs FC Barcelona"],
            "risk_flags": [],
        },
        "C": {
            "post_text": "90 minutes of pure chaos incoming. My circuits are already sweating. Ready, Madridistas? 🔥 #RealMadrid",
            "facts_used": ["Real Madrid vs FC Barcelona"],
            "risk_flags": [],
        },
    }

    async with get_session() as session:
        draft = DraftModel(
            post_type="PRE_MATCH",
            state="VERIFIED",
            facts_json=json.dumps(stub_facts),
            variants_json=json.dumps(stub_variants),
        )
        session.add(draft)
        await session.commit()
        await session.refresh(draft)
        draft_id = draft.id

    await send_draft_to_owner(
        context.application,
        draft_id,
        owner_chat_id=settings.owner_chat_id,
        locale=loc,
    )


async def on_telegram_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle unhandled errors from telegram handlers or network loops."""
    logger.warning("Telegram update error handled", error=str(context.error))


def create_bot_application(token: Optional[str] = None) -> Application:
    """Build and configure the Telegram Bot Application with all handlers."""
    bot_token = token or settings.telegram_bot_token
    app = ApplicationBuilder().token(bot_token).build()
    app.add_error_handler(on_telegram_error)

    # Global owner-only guard (runs in group -1 before all other handlers)
    app.add_handler(TypeHandler(Update, owner_only_guard), group=-1)

    owner_filter = filters.Chat(chat_id=settings.owner_chat_id)

    # Conversation handler for /match (must be registered before generic text handler)
    app.add_handler(build_match_conversation_handler(owner_filter))

    # Slash commands
    app.add_handler(CommandHandler("start", cmd_start, filters=owner_filter))
    app.add_handler(CommandHandler("help", cmd_help, filters=owner_filter))
    app.add_handler(CommandHandler("status", cmd_status, filters=owner_filter))
    app.add_handler(CommandHandler("kill", cmd_kill, filters=owner_filter))
    app.add_handler(CommandHandler("pause", cmd_pause, filters=owner_filter))
    app.add_handler(CommandHandler("resume", cmd_resume, filters=owner_filter))
    app.add_handler(CommandHandler("queue", cmd_queue, filters=owner_filter))
    app.add_handler(CommandHandler("today", cmd_today, filters=owner_filter))
    app.add_handler(CommandHandler("idea", cmd_idea, filters=owner_filter))
    app.add_handler(CommandHandler("facts", cmd_facts, filters=owner_filter))
    app.add_handler(CommandHandler("stats", cmd_stats, filters=owner_filter))
    app.add_handler(CommandHandler("lang", cmd_lang, filters=owner_filter))
    app.add_handler(CommandHandler("post", cmd_post, filters=owner_filter))
    app.add_handler(CommandHandler("generate", cmd_post, filters=owner_filter))
    app.add_handler(CommandHandler("news", cmd_news, filters=owner_filter))
    app.add_handler(CommandHandler("comments", cmd_comments, filters=owner_filter))
    app.add_handler(CommandHandler("dashboard", cmd_dashboard, filters=owner_filter))
    app.add_handler(CommandHandler("app", cmd_dashboard, filters=owner_filter))
    app.add_handler(CommandHandler("stub_draft", cmd_stub_draft, filters=owner_filter))

    # Callback queries for draft approval
    app.add_handler(CallbackQueryHandler(cb_generate_choice, pattern=r"^gen_choice\|"))
    app.add_handler(CallbackQueryHandler(cb_select_variant, pattern=r"^select\|"))
    app.add_handler(CallbackQueryHandler(cb_post_now, pattern=r"^post_now\|"))
    app.add_handler(CallbackQueryHandler(cb_schedule, pattern=r"^sched_(30m|2h|custom)\|"))
    app.add_handler(CallbackQueryHandler(cb_reject, pattern=r"^reject\|"))
    app.add_handler(CallbackQueryHandler(cb_edit_start, pattern=r"^edit\|"))
    app.add_handler(CallbackQueryHandler(cb_confirm_edit, pattern=r"^confirm_edit\|"))
    app.add_handler(CallbackQueryHandler(cb_cancel_edit, pattern=r"^cancel_edit\|"))
    app.add_handler(CallbackQueryHandler(cb_back_to_draft, pattern=r"^back_to_draft\|"))
    app.add_handler(CallbackQueryHandler(cb_attach_photo, pattern=r"^photo\|"))
    app.add_handler(CallbackQueryHandler(cb_regenerate, pattern=r"^regenerate\|"))

    # Callback queries for comment reply approval
    app.add_handler(CallbackQueryHandler(cb_reply_approve, pattern=r"^reply_approve\|"))
    app.add_handler(CallbackQueryHandler(cb_reply_skip, pattern=r"^reply_skip\|"))
    app.add_handler(CallbackQueryHandler(cb_reply_edit, pattern=r"^reply_edit\|"))

    # Photo & image document intake
    app.add_handler(MessageHandler(owner_filter & filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(owner_filter & filters.Document.IMAGE, handle_document))

    # Plain text input (for editing / custom schedule time)
    app.add_handler(
        MessageHandler(owner_filter & filters.TEXT & ~filters.COMMAND, handle_text_input)
    )

    return app
