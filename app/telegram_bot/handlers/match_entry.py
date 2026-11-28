"""Manual match entry ConversationHandler (/match) for competitions outside free tier."""

from __future__ import annotations

import random
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import (
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from app.config import settings
from app.db.models import MatchModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.telegram_bot.i18n import t

logger = get_logger("madridista.bot.match_entry")

COMPETITION, HOME_TEAM, AWAY_TEAM, SCORE, NOTES = range(5)


def _locale(context: ContextTypes.DEFAULT_TYPE) -> str:
    return context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]


async def match_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    context.user_data["manual_match"] = {}  # type: ignore[union-attr]
    await update.message.reply_text(t("match_prompt_competition", loc))  # type: ignore[union-attr]
    return COMPETITION


async def match_competition(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    context.user_data["manual_match"]["competition"] = update.message.text.strip()  # type: ignore[union-attr]
    await update.message.reply_text(t("match_prompt_home", loc))  # type: ignore[union-attr]
    return HOME_TEAM


async def match_home(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    context.user_data["manual_match"]["home"] = update.message.text.strip()  # type: ignore[union-attr]
    await update.message.reply_text(t("match_prompt_away", loc))  # type: ignore[union-attr]
    return AWAY_TEAM


async def match_away(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    context.user_data["manual_match"]["away"] = update.message.text.strip()  # type: ignore[union-attr]
    await update.message.reply_text(t("match_prompt_score", loc))  # type: ignore[union-attr]
    return SCORE


async def match_score(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    score_text = update.message.text.strip()  # type: ignore[union-attr]
    context.user_data["manual_match"]["score"] = score_text  # type: ignore[union-attr]
    await update.message.reply_text(t("match_prompt_notes", loc))  # type: ignore[union-attr]
    return NOTES


async def _save_manual_match(
    update: Update, context: ContextTypes.DEFAULT_TYPE, notes: str = ""
) -> int:
    loc = _locale(context)
    data = context.user_data.pop("manual_match", {})  # type: ignore[union-attr]

    home = data.get("home", "Real Madrid")
    away = data.get("away", "Opponent")
    comp = data.get("competition", "Manual Match")
    score_str = data.get("score", "TBD")

    home_score = None
    away_score = None
    status = "SCHEDULED"
    if "-" in score_str:
        parts = score_str.split("-", 1)
        try:
            home_score = int(parts[0].strip())
            away_score = int(parts[1].strip())
            status = "FINISHED"
        except ValueError:
            pass

    manual_id = random.randint(900_000_000, 999_999_999)
    async with get_session() as session:
        match = MatchModel(
            id=manual_id,
            competition_code="MANUAL",
            competition_name=comp,
            home_team=home,
            away_team=away,
            home_score=home_score,
            away_score=away_score,
            status=status,
            utc_date=datetime.now(timezone.utc),
            is_manual=True,
            scorers_known=bool(notes),
            raw_data=notes or None,
        )
        session.add(match)
        await session.commit()

    logger.info("Manual match saved", match_id=manual_id, home=home, away=away, score=score_str)
    await update.message.reply_text(  # type: ignore[union-attr]
        t("match_saved", loc, home=home, away=away, competition=comp, score=score_str)
    )
    return ConversationHandler.END


async def match_notes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    notes = update.message.text.strip()  # type: ignore[union-attr]
    return await _save_manual_match(update, context, notes=notes)


async def match_skip_notes(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    await update.message.reply_text(t("skip", loc))  # type: ignore[union-attr]
    return await _save_manual_match(update, context, notes="")


async def match_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    loc = _locale(context)
    context.user_data.pop("manual_match", None)  # type: ignore[union-attr]
    await update.message.reply_text(t("edit_cancelled", loc))  # type: ignore[union-attr]
    return ConversationHandler.END


def build_match_conversation_handler(owner_filter: filters.BaseFilter) -> ConversationHandler:
    """Build the /match ConversationHandler restricted to owner_filter."""
    text_only = owner_filter & filters.TEXT & ~filters.COMMAND
    return ConversationHandler(
        entry_points=[CommandHandler("match", match_start, filters=owner_filter)],
        states={
            COMPETITION: [MessageHandler(text_only, match_competition)],
            HOME_TEAM: [MessageHandler(text_only, match_home)],
            AWAY_TEAM: [MessageHandler(text_only, match_away)],
            SCORE: [MessageHandler(text_only, match_score)],
            NOTES: [
                CommandHandler("skip", match_skip_notes, filters=owner_filter),
                MessageHandler(text_only, match_notes),
            ],
        },
        fallbacks=[CommandHandler("cancel", match_cancel, filters=owner_filter)],
    )
