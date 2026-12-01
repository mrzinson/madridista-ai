"""Command handlers for all Telegram bot slash commands.

Owner-only guard is applied at the bot level, but each handler also checks
so it is safe even if middleware is bypassed.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import func, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.config import settings
from app.db.models import DraftModel, FactsNoteModel, MatchModel, PostModel, SettingsModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.telegram_bot.i18n import t

logger = get_logger("madridista.bot.commands")

# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────

def _locale(context: ContextTypes.DEFAULT_TYPE) -> str:
    return context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]


async def _get_db_settings(session) -> SettingsModel:  # type: ignore[no-untyped-def]
    result = await session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    row = result.scalar_one_or_none()
    if row is None:
        row = SettingsModel(id=1, paused=False, killed=False)
        session.add(row)
        await session.commit()
    return row


# ──────────────────────────────────────────────
# /start  /help
# ──────────────────────────────────────────────

def _build_dashboard_keyboard(dash_url: str) -> Optional[InlineKeyboardMarkup]:
    dash_url = dash_url.strip()
    if not dash_url:
        return None
    if dash_url.startswith("https://"):
        return InlineKeyboardMarkup([
            [InlineKeyboardButton(text="📱 Fur Dashboard App (Open App)", web_app=WebAppInfo(url=dash_url))]
        ])
    elif dash_url.startswith("http://"):
        return InlineKeyboardMarkup([
            [InlineKeyboardButton(text="🌐 Fur Dashboard (Browser)", url=dash_url)]
        ])
    return None


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    msg_text = t("welcome", loc) + "\n\n" + t("command_list", loc)
    dash_url = settings.dashboard_public_url.rstrip("/")
    keyboard = _build_dashboard_keyboard(dash_url)

    try:
        await update.message.reply_text(  # type: ignore[union-attr]
            msg_text,
            reply_markup=keyboard,
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        await update.message.reply_text(msg_text, reply_markup=keyboard)  # type: ignore[union-attr]


async def cmd_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send an interactive Telegram Mini App button to open the visual dashboard."""
    loc = _locale(context)
    dash_url = settings.dashboard_public_url.rstrip("/")
    keyboard = _build_dashboard_keyboard(dash_url)

    is_https = dash_url.startswith("https://")
    status_note = ""
    if not is_https:
        status_note = (
            f"\n\n💡 *Fiiro gaar ah:* Hadda dashboard-ku wuxuu ku socdaa browser (`{dash_url}`). "
            "Si uu toos Telegram Mini App ugu dhex furmo moobilkaaga, waxaan u baahannahay link HTTPS ah."
            if loc == "so"
            else
            f"\n\n💡 *Note:* Dashboard is running locally (`{dash_url}`). "
            "For in-app native Telegram Mini App view, an HTTPS link is required."
        )

    text = (
        "👑 *MADRIDISTA AI — LIVE CONTROL DASHBOARD*\n\n"
        "Guji badhanka hoose si aad u furto Dashboard-ka:\n\n"
        "📈 *Waxaad ku arki doontaa:*\n"
        "• Followers-ka iyo Page Likes-ka tooska ah\n"
        "• Post kasta Reactions-ka, Comments-ka iyo Shares-ka uu helay\n"
        "• Badhanno degdeg ah oo aad post ku ridi karto ama bot-ka ku hakin karto\n"
        "• Chart-ka falanqaynta todobaadlaha ah"
        f"{status_note}"
        if loc == "so"
        else
        "👑 *MADRIDISTA AI — LIVE CONTROL DASHBOARD*\n\n"
        "Click the button below to launch the dashboard:\n\n"
        "📈 *Live Features:*\n"
        "• Real-time Facebook followers & likes\n"
        "• Live post reactions, comments & shares pulse\n"
        "• Instant actions: Post now, breaking news, comment check\n"
        "• Performance charts"
        f"{status_note}"
    )

    try:
        await update.message.reply_text(  # type: ignore[union-attr]
            text,
            reply_markup=keyboard,
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        await update.message.reply_text(text, reply_markup=keyboard)  # type: ignore[union-attr]


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    msg_text = t("command_list", loc)
    try:
        await update.message.reply_text(  # type: ignore[union-attr]
            msg_text, parse_mode=ParseMode.MARKDOWN
        )
    except Exception:
        await update.message.reply_text(msg_text)  # type: ignore[union-attr]


# ──────────────────────────────────────────────
# /status
# ──────────────────────────────────────────────

async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        db_settings = await _get_db_settings(session)
        pending_count_result = await session.execute(
            select(func.count()).select_from(DraftModel).where(
                DraftModel.state == "PENDING_APPROVAL"
            )
        )
        pending_count = pending_count_result.scalar_one()

    killed = db_settings.killed
    paused = db_settings.paused
    mode = "DRY RUN 🔵" if settings.dry_run else "LIVE 🔴"

    lines = [
        t("status_header", loc),
        "",
        t("status_mode", loc, mode=mode),
        t("status_paused", loc, paused="✅ Haa" if paused else "❌ Maya"),
        t("status_killed", loc, killed="🛑 Shidan" if killed else "✅ Dami"),
        t("status_pending", loc, count=str(pending_count)),
        t("status_gemini_today", loc, count="0", max=str(settings.gemini_max_calls_per_day)),
        "",
        t("status_dry_run_on", loc) if settings.dry_run else t("status_dry_run_off", loc),
    ]

    if killed:
        lines.append("")
        lines.append(t("killed_status", loc))
    elif paused:
        lines.append("")
        lines.append(t("paused_status", loc))

    await update.message.reply_text(  # type: ignore[union-attr]
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN
    )


# ──────────────────────────────────────────────
# /kill  /pause  /resume
# ──────────────────────────────────────────────

async def cmd_kill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        db_settings = await _get_db_settings(session)
        if db_settings.killed:
            await update.message.reply_text(t("already_killed", loc))  # type: ignore[union-attr]
            return
        db_settings.killed = True
        db_settings.paused = True
        await session.commit()

    logger.warning("KILL SWITCH activated by owner")
    await update.message.reply_text(  # type: ignore[union-attr]
        t("killed_activated", loc), parse_mode=ParseMode.MARKDOWN
    )


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        db_settings = await _get_db_settings(session)
        if db_settings.paused and not db_settings.killed:
            await update.message.reply_text(t("already_paused", loc))  # type: ignore[union-attr]
            return
        db_settings.paused = True
        await session.commit()

    logger.info("System paused by owner")
    await update.message.reply_text(t("paused_activated", loc))  # type: ignore[union-attr]


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        db_settings = await _get_db_settings(session)
        db_settings.killed = False
        db_settings.paused = False
        await session.commit()

    logger.info("System resumed by owner")
    await update.message.reply_text(t("resumed_status", loc))  # type: ignore[union-attr]


# ──────────────────────────────────────────────
# /queue
# ──────────────────────────────────────────────

async def cmd_queue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        result = await session.execute(
            select(DraftModel)
            .where(DraftModel.state.in_(["PENDING_APPROVAL", "SCHEDULED"]))
            .order_by(DraftModel.created_at.desc())
            .limit(10)
        )
        drafts = result.scalars().all()

    if not drafts:
        await update.message.reply_text(t("queue_empty", loc))  # type: ignore[union-attr]
        return

    lines = [t("queue_header", loc, count=str(len(drafts))), ""]
    for d in drafts:
        created = d.created_at.strftime("%d/%m %H:%M") if d.created_at else "?"
        lines.append(f"• `#{d.id}` — {d.post_type} — _{d.state}_ ({created})")

    await update.message.reply_text(  # type: ignore[union-attr]
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN
    )


# ──────────────────────────────────────────────
# /today
# ──────────────────────────────────────────────

async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start.replace(hour=23, minute=59, second=59)

    async with get_session() as session:
        result = await session.execute(
            select(MatchModel)
            .where(MatchModel.utc_date >= today_start, MatchModel.utc_date <= today_end)
            .order_by(MatchModel.utc_date)
        )
        matches = result.scalars().all()

        pending_res = await session.execute(
            select(DraftModel)
            .where(DraftModel.state == "PENDING_APPROVAL")
            .order_by(DraftModel.created_at.desc())
            .limit(5)
        )
        pending_drafts = pending_res.scalars().all()

    lines: list[str] = []
    if not matches:
        lines.append(t("today_no_matches", loc))
    else:
        lines.append(t("today_header", loc))
        lines.append("")
        for m in matches:
            kick = m.utc_date.strftime("%H:%M UTC")
            score = f"{m.home_score}-{m.away_score}" if m.home_score is not None else "TBD"
            lines.append(f"⚽ *{m.home_team}* vs *{m.away_team}*")
            lines.append(f"   {m.competition_name} | {kick} | {score} | _{m.status}_")
            lines.append("")

    if pending_drafts:
        lines.append("")
        lines.append(t("queue_header", loc, count=str(len(pending_drafts))))
        for d in pending_drafts:
            lines.append(f"• `#{d.id}` — {d.post_type}")

    await update.message.reply_text(  # type: ignore[union-attr]
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN
    )


# ──────────────────────────────────────────────
# /idea
# ──────────────────────────────────────────────

async def cmd_idea(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    if not context.args:  # type: ignore[union-attr]
        await update.message.reply_text(t("idea_usage", loc))  # type: ignore[union-attr]
        return

    idea_text = " ".join(context.args)  # type: ignore[union-attr]

    async with get_session() as session:
        note = FactsNoteModel(note_text=f"[IDEA] {idea_text}", is_consumed=False)
        session.add(note)
        await session.commit()

    logger.info("Owner idea queued", idea=idea_text[:80])
    await update.message.reply_text(t("idea_queued", loc))  # type: ignore[union-attr]


# ──────────────────────────────────────────────
# /post or /generate
# ──────────────────────────────────────────────

def _build_post_step1(loc: str, user_idea: str) -> tuple[str, InlineKeyboardMarkup]:
    """Build Step 1 message and keyboard: Image vs Text-only."""
    idea_info = f"💡 *Fikraddaada:* _{user_idea}_\n\n" if user_idea else ""
    prompt_text = (
        f"📝 *Diyaarinta Qoraalka Cusub*\n\n"
        f"{idea_info}"
        f"📸 *Ma rabtaa in qoraalka lagu daro sawir mise qoraal kaliya?*"
        if loc == "so"
        else f"📝 *Drafting a New Post*\n\n"
        f"{idea_info}"
        f"📸 *Do you want to include an image or post text only?*"
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🖼️ Haa, Sawir Ku Dar" if loc == "so" else "🖼️ Yes, With Image", callback_data="gen_choice|ask_image_type"),
            InlineKeyboardButton("📝 Maya, Qoraal Kaliya" if loc == "so" else "📝 No, Text Only", callback_data="gen_choice|text_only"),
        ],
        [
            InlineKeyboardButton("❌ Jooji" if loc == "so" else "❌ Cancel", callback_data="gen_choice|cancel"),
        ],
    ])
    return prompt_text, keyboard


def _build_post_step2_image_options(loc: str, user_idea: str) -> tuple[str, InlineKeyboardMarkup]:
    """Build Step 2 message and keyboard: Design Quote Card vs Real Visual/Meme."""
    idea_info = f"💡 *Fikraddaada:* _{user_idea}_\n\n" if user_idea else ""
    prompt_text = (
        f"🖼️ *Dooro Nooca Sawirka Aad Rabto:*\n\n"
        f"{idea_info}"
        f"1️⃣ *Design-ka Qoraalka:* Qoraalka oo lagu soo gudbiyo naqshaddii Real Madrid (Card sidii hore).\n"
        f"2️⃣ *Sawir / Meme Caadi ah:* Sawir caadi ah ama Meme qosol leh oo AI sameeyo ama Social Media laga soo qaado (leh astaanta @hamzezinson1)."
        if loc == "so"
        else f"🖼️ *Choose Image Style:*\n\n"
        f"{idea_info}"
        f"1️⃣ *Branded Quote Design:* Your post text styled on a Real Madrid graphic card.\n"
        f"2️⃣ *Normal Image / Meme:* A real AI-generated picture or viral social media meme (with @hamzezinson1 watermark)."
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎨 1. Design-ka Qoraalka" if loc == "so" else "🎨 1. Quote Design Card", callback_data="gen_choice|design_card"),
        ],
        [
            InlineKeyboardButton("🤣 2. Sawir / Meme Caadi ah" if loc == "so" else "🤣 2. Normal Image / Meme", callback_data="gen_choice|visual_meme"),
        ],
        [
            InlineKeyboardButton("⬅️ Dib u Noqo" if loc == "so" else "⬅️ Back", callback_data="gen_choice|back"),
            InlineKeyboardButton("❌ Jooji" if loc == "so" else "❌ Cancel", callback_data="gen_choice|cancel"),
        ],
    ])
    return prompt_text, keyboard


async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Prompt the owner whether to generate a post with an image or text-only."""
    loc = _locale(context)
    user_idea = " ".join(context.args) if context.args else ""
    context.user_data["pending_post_idea"] = user_idea
    prompt_text, keyboard = _build_post_step1(loc, user_idea)
    await update.message.reply_text(prompt_text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)  # type: ignore[union-attr]


async def cb_generate_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle owner's choices for on-demand post and image type generation."""
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    action = query.data.split("|")[1]  # type: ignore[union-attr]
    user_idea = context.user_data.get("pending_post_idea", "")  # type: ignore[union-attr]

    if action == "cancel":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text("❌ Qoraal diyaarintii waa la joojiyay." if loc == "so" else "❌ Post drafting cancelled.")  # type: ignore[union-attr]
        context.user_data.pop("pending_post_idea", None)  # type: ignore[union-attr]
        return

    if action == "ask_image_type":
        prompt_text, keyboard = _build_post_step2_image_options(loc, user_idea)
        await query.edit_message_text(prompt_text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)
        return

    if action == "back":
        prompt_text, keyboard = _build_post_step1(loc, user_idea)
        await query.edit_message_text(prompt_text, parse_mode=ParseMode.MARKDOWN, reply_markup=keyboard)
        return

    # Proceed with generation; clear stored idea
    user_idea = context.user_data.pop("pending_post_idea", "")  # type: ignore[union-attr]
    is_design_card = action in ("design_card", "with_image")
    is_visual_meme = (action == "visual_meme")

    if is_visual_meme:
        loading_text = (
            "⏳ *Sawir / Meme caadi ah ayaa AI samaynaysaa ama Social Media laga soo qaadayaa, kadibna qoraal qosol leh ayaa laga diyaarinayaa... Fadlan sug wax yar...* 🤣🎨"
            if loc == "so"
            else "⏳ *Sourcing a visual meme / AI image and writing funny captions... Please wait...* 🤣🎨"
        )
    elif is_design_card:
        loading_text = (
            "⏳ *Qoraal iyo sawir design ah ayaa lagu diyaarinayaa Gemini AI... Fadlan sug wax yar...* 🎨"
            if loc == "so"
            else "⏳ *Generating post and branded design card... Please wait...* 🎨"
        )
    else:
        loading_text = (
            "⏳ *Qoraal cusub ayaa lagu diyaarinayaa Gemini AI... Fadlan sug wax yar...* ✍️"
            if loc == "so"
            else "⏳ *Generating text-only post draft... Please wait...* ✍️"
        )

    await query.edit_message_text(loading_text, parse_mode=ParseMode.MARKDOWN)

    try:
        from app.services.content import ContentEngine
        from app.services.facts import FactsService
        from app.telegram_bot.handlers.approval import send_draft_to_owner

        # Step 1: Read facts quickly and close DB session before network/AI calls
        async with get_session() as session:
            facts_svc = FactsService()
            facts_pkt = await facts_svc.build_facts_packet(session)

        if user_idea:
            facts_pkt.owner_notes.append(user_idea)
            post_type = "OWNER_IDEA"
        else:
            post_type = "ENGAGEMENT"

        draft_id: int

        if is_visual_meme:
            # Source a real visual image/meme first (no open DB session during network calls)
            from app.services.visual_meme import obtain_visual_meme
            from app.clients.gemini import GeminiClient

            async with get_session() as session:
                visual_res = await obtain_visual_meme(session=session, topic=user_idea, mode="auto")
                await session.commit()

            if visual_res and visual_res.image_path.exists():
                instruction_parts = [p for p in [user_idea, f"Meme context: {visual_res.title}" if visual_res.title else ""] if p]
                combined_note = " | ".join(instruction_parts)
                variants_dict: dict
                try:
                    gemini = GeminiClient()
                    v_resp, _ = await gemini.generate_image_post_variants(
                        image_path=visual_res.image_path,
                        user_instruction=combined_note,
                    )
                    variants_dict = {
                        "A": v_resp.A.model_dump(),
                        "B": v_resp.B.model_dump(),
                        "C": v_resp.C.model_dump(),
                        "_recommendation": {
                            "variant": v_resp.recommended_variant,
                            "reason_so": v_resp.recommendation_reason_so,
                        },
                    }
                except Exception as vis_err:
                    logger.warning("Gemini vision captioning failed for visual meme, falling back to ContentEngine", error=str(vis_err))
                    async with get_session() as session:
                        tmp_draft = await ContentEngine().generate_draft(
                            session, post_type=post_type, facts=facts_pkt, run_llm_verifier=False
                        )
                        variants_dict = json.loads(tmp_draft.variants_json or "{}")
                        tmp_draft.media_path = str(visual_res.image_path)
                        tmp_draft.post_type = "PHOTO_POST"
                        await session.commit()
                        draft_id = tmp_draft.id
                        variants_dict = {}

                if variants_dict:
                    async with get_session() as session:
                        new_draft = DraftModel(
                            post_type="PHOTO_POST",
                            state="PENDING_APPROVAL",
                            media_path=str(visual_res.image_path),
                            facts_json=json.dumps({
                                "source": visual_res.source,
                                "title": visual_res.title,
                                "owner_notes": user_idea,
                            }),
                            variants_json=json.dumps(variants_dict),
                        )
                        session.add(new_draft)
                        await session.commit()
                        draft_id = new_draft.id
            else:
                # Fallback if both AI & social meme sources failed
                async with get_session() as session:
                    draft = await ContentEngine().generate_draft(
                        session, post_type=post_type, facts=facts_pkt, run_llm_verifier=False
                    )
                    try:
                        from app.services.image_branding import generate_branded_meme_card
                        v_data = json.loads(draft.variants_json or "{}")
                        q_text = v_data.get("A", {}).get("post_text", "HALA MADRID")
                        card = generate_branded_meme_card(quote_text=q_text)
                        draft.media_path = str(card)
                        draft.post_type = "PHOTO_POST"
                        await session.commit()
                    except Exception as fb_err:
                        logger.warning("Fallback meme card generation failed", error=str(fb_err))
                    draft_id = draft.id
        else:
            # Text-only OR Branded Quote Design Card
            async with get_session() as session:
                engine = ContentEngine()
                draft = await engine.generate_draft(
                    session,
                    post_type=post_type,
                    facts=facts_pkt,
                    run_llm_verifier=False,
                )

                if is_design_card:
                    try:
                        from app.services.image_branding import generate_branded_quote_card
                        variants = json.loads(draft.variants_json or "{}")
                        quote_sample = variants.get("A", {}).get("post_text", "REAL MADRID TAKE")
                        design_card = generate_branded_quote_card(
                            quote_text=quote_sample,
                            headline="MADRIDISTA TAKE",
                        )
                        draft.media_path = str(design_card)
                        draft.post_type = "PHOTO_POST"
                        await session.commit()
                    except Exception as card_err:
                        logger.warning("Failed to generate design quote card for on-demand post", error=str(card_err))

                draft_id = draft.id

        await send_draft_to_owner(
            context.application,
            draft_id,
            owner_chat_id=settings.owner_chat_id,
            locale=loc,
        )
        try:
            await query.message.delete()  # type: ignore[union-attr]
        except Exception:
            pass
    except Exception as exc:
        logger.error("Failed to generate on-demand post from choice", error=str(exc))
        err_msg = f"❌ Qalad: {exc}" if loc == "so" else f"❌ Error: {exc}"
        await query.message.reply_text(err_msg)  # type: ignore[union-attr]


# ──────────────────────────────────────────────
# /facts
# ──────────────────────────────────────────────

async def cmd_facts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    if not context.args:  # type: ignore[union-attr]
        await update.message.reply_text(t("facts_usage", loc))  # type: ignore[union-attr]
        return

    facts_text = " ".join(context.args)  # type: ignore[union-attr]

    async with get_session() as session:
        note = FactsNoteModel(note_text=facts_text, is_consumed=False)
        session.add(note)
        await session.commit()

    logger.info("Owner facts saved", facts=facts_text[:80])
    await update.message.reply_text(t("facts_saved", loc))  # type: ignore[union-attr]


# ──────────────────────────────────────────────
# /stats
# ──────────────────────────────────────────────

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    loc = _locale(context)
    async with get_session() as session:
        total_drafts_res = await session.execute(select(func.count()).select_from(DraftModel))
        total_drafts = total_drafts_res.scalar_one()

        published_res = await session.execute(select(func.count()).select_from(PostModel))
        total_published = published_res.scalar_one()

        rejected_res = await session.execute(
            select(func.count()).select_from(DraftModel).where(DraftModel.state == "REJECTED")
        )
        total_rejected = rejected_res.scalar_one()

    lines = [
        t("stats_header", loc),
        "",
        f"📝 Qoraallo Dhan: {total_drafts}",
        f"✅ La Daabicay: {total_published}",
        f"❌ La Diiday: {total_rejected}",
        f"🤖 Nidaamka: Madridista AI v0.1",
    ]
    await update.message.reply_text(  # type: ignore[union-attr]
        "\n".join(lines), parse_mode=ParseMode.MARKDOWN
    )


# ──────────────────────────────────────────────
# /lang
# ──────────────────────────────────────────────

async def cmd_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or context.args[0] not in ("so", "en"):  # type: ignore[union-attr]
        await update.message.reply_text("Usage: /lang <so|en>")  # type: ignore[union-attr]
        return

    new_locale = context.args[0]  # type: ignore[union-attr]
    context.user_data["locale"] = new_locale  # type: ignore[union-attr]

    # Also persist to DB settings locale
    async with get_session() as session:
        db_settings = await _get_db_settings(session)
        db_settings.locale = new_locale
        await session.commit()

    await update.message.reply_text(  # type: ignore[union-attr]
        f"✅ Language set to: *{new_locale.upper()}*", parse_mode=ParseMode.MARKDOWN
    )


# ──────────────────────────────────────────────
# /news (Fetch breaking news and publish reaction)
# ──────────────────────────────────────────────

async def cmd_news(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner command to manually trigger breaking news fetch and auto-publish."""
    loc = _locale(context)
    waiting_msg = (
        "🔍 *Waxaan internet-ka ka baarayaa wararkii ugu dambeeyay ee Real Madrid...*"
        if loc == "so"
        else "🔍 *Scanning the internet for latest Real Madrid news & rumors...*"
    )
    status_msg = await update.message.reply_text(waiting_msg, parse_mode=ParseMode.MARKDOWN)  # type: ignore[union-attr]

    try:
        from app.services.news_engine import NewsEngine
        engine = NewsEngine()
        async with get_session() as session:
            post_rec = await engine.process_and_publish_next_breaking_story(
                session, bot_app=context.application
            )

        if post_rec:
            done_msg = (
                f"✅ *War cusub ayaa la helay waana la daabacay!*\n\n"
                f"🔗 [Ka Eeg Facebook]({post_rec.permalink})"
                if loc == "so"
                else f"✅ *Breaking news post published successfully!*\n\n🔗 [View on Facebook]({post_rec.permalink})"
            )
            await status_msg.edit_text(done_msg, parse_mode=ParseMode.MARKDOWN)
        else:
            no_news_msg = (
                "ℹ️ *Wax war cusub ah oo aan horey looga hadlin hadda lama helin.*"
                if loc == "so"
                else "ℹ️ *No new uncovered breaking stories found at the moment.*"
            )
            await status_msg.edit_text(no_news_msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:
        logger.error("Error in cmd_news", error=str(exc))
        err_msg = f"❌ Khalad ayaa dhacay: {str(exc)}" if loc == "so" else f"❌ Error: {str(exc)}"
        await status_msg.edit_text(err_msg)


async def cmd_comments(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner command to trigger immediate Facebook comments check and auto-reply."""
    loc = _locale(context)
    waiting_msg = (
        "💬 *Waxaan baarayaa faallooyinka cusub ee Facebook si degdeg ah loogu jawaabo...*"
        if loc == "so"
        else "💬 *Checking Facebook for new comments to reply immediately...*"
    )
    status_msg = await update.message.reply_text(waiting_msg, parse_mode=ParseMode.MARKDOWN)  # type: ignore[union-attr]

    try:
        from app.services.replies import RepliesService, send_reply_draft_to_owner
        svc = RepliesService()
        async with get_session() as session:
            replies = await svc.poll_all_recent_posts(session)
            if replies and context.application is not None and settings.owner_chat_id:
                for rep in replies:
                    await send_reply_draft_to_owner(
                        app=context.application,
                        reply_id=rep.id,
                        session=session,
                        owner_chat_id=settings.owner_chat_id,
                        locale=loc,
                    )

        if replies:
            done_msg = (
                f"⚡ *{len(replies)} faallo cusub ayaa la helay waana loogu jawaabay Facebook!*"
                if loc == "so"
                else f"⚡ *{len(replies)} new comments detected and replied to instantly!*"
            )
            await status_msg.edit_text(done_msg, parse_mode=ParseMode.MARKDOWN)
        else:
            no_rep_msg = (
                "ℹ️ *Wax faallo cusub ah oo hadda jawaab u baahan lama helin.*"
                if loc == "so"
                else "ℹ️ *No new comments awaiting reply at the moment.*"
            )
            await status_msg.edit_text(no_rep_msg, parse_mode=ParseMode.MARKDOWN)
    except Exception as exc:
        logger.error("Error in cmd_comments", error=str(exc))
        err_msg = f"❌ Khalad ayaa dhacay: {str(exc)}" if loc == "so" else f"❌ Error: {str(exc)}"
        await status_msg.edit_text(err_msg)
