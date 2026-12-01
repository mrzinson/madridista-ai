"""Approval flow handlers: callback queries for draft variant selection,
editing, regeneration, photo attachment, and publish/schedule actions.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.clients.facebook import FacebookClient
from app.config import settings
from app.db.models import (
    AuditLogModel,
    CommentModel,
    DraftModel,
    PostModel,
    ReplyModel,
    SettingsModel,
)
from app.db.session import get_session
from app.logging_conf import get_logger
from app.telegram_bot.i18n import t
from app.telegram_bot.keyboards import draft_approval_keyboard, publish_timing_keyboard

logger = get_logger("madridista.bot.approval")

# Conversation states
AWAITING_EDIT_TEXT = "AWAITING_EDIT_TEXT"
AWAITING_SCHEDULE_TIME = "AWAITING_SCHEDULE_TIME"
AWAITING_REPLY_EDIT_TEXT = "AWAITING_REPLY_EDIT_TEXT"


def _locale(context: ContextTypes.DEFAULT_TYPE) -> str:
    return context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]


async def _audit(session, entity_id: str, action: str, prev: str, new: str, details: str = "") -> None:
    log = AuditLogModel(
        entity_type="draft",
        entity_id=entity_id,
        action=action,
        previous_state=prev,
        new_state=new,
        details=details,
    )
    session.add(log)


async def _get_draft(session, draft_id: int) -> Optional[DraftModel]:
    result = await session.execute(select(DraftModel).where(DraftModel.id == draft_id))
    return result.scalar_one_or_none()


def format_variants_preview_lines(variants: dict, locale: str = "so") -> list[str]:
    """Format A/B/C English posts + owner-only Somali translations + AI recommendation."""
    lines: list[str] = []
    for key, label_key in [("A", "variant_a"), ("B", "variant_b"), ("C", "variant_c")]:
        entry = variants.get(key, {})
        if isinstance(entry, dict):
            post_text = entry.get("post_text", "")
            so_trans = (entry.get("somali_translation") or "").strip()
        else:
            post_text = str(entry)
            so_trans = ""

        if post_text:
            lines.append(t(label_key, locale, text=post_text))
            if so_trans:
                lines.append(f"🇸🇴 _Turjumaad:_ {so_trans}")
            lines.append("")

    rec = variants.get("_recommendation")
    if isinstance(rec, dict) and rec.get("variant"):
        rec_var = str(rec.get("variant", "A")).strip().upper()
        reason_so = str(rec.get("reason_so") or "").strip()
        if rec_var not in ("A", "B", "C"):
            rec_var = "A"
        lines.append(f"🤖 *Talada AI-ga:* Waxaan kugula talinayaa *Variant {rec_var}*")
        if reason_so:
            lines.append(f"💡 _{reason_so}_")
        lines.append("")

    return lines


# ─────────────────────────────────────────────────────
# send_draft_to_owner  (called by content engine & stubs)
# ─────────────────────────────────────────────────────

async def send_draft_to_owner(
    app,  # telegram Application
    draft_id: int,
    *,
    owner_chat_id: int,
    locale: str = "so",
) -> None:
    """Format a draft message and send it to the owner for approval."""
    async with get_session() as session:
        draft = await _get_draft(session, draft_id)
        if not draft:
            logger.error("send_draft_to_owner: draft not found", draft_id=draft_id)
            return

        try:
            variants: dict = json.loads(draft.variants_json)
        except (json.JSONDecodeError, TypeError):
            variants = {}

        try:
            facts: dict = json.loads(draft.facts_json)
        except (json.JSONDecodeError, TypeError):
            facts = {}

        post_type = draft.post_type
        risk_flags = draft.risk_flags or ""
        warning = draft.warning_notes or ""

    lines: list[str] = [
        t("draft_header", locale, post_type=post_type),
        "",
    ]

    # Facts summary (compact)
    if facts:
        facts_summary_parts = []
        if facts.get("match"):
            m = facts["match"]
            facts_summary_parts.append(
                f"⚽ {m.get('home_team','?')} vs {m.get('away_team','?')}"
            )
            if m.get("home_score") is not None:
                facts_summary_parts.append(
                    f"   Score: {m['home_score']}-{m['away_score']}"
                )
        if facts.get("owner_notes"):
            facts_summary_parts.append(f"📝 Notes: {facts['owner_notes'][:100]}")
        if facts_summary_parts:
            lines.append(t("draft_facts", locale, facts="\n".join(facts_summary_parts)))
            lines.append("")

    # Unverified warning
    if warning:
        lines.append(t("draft_unverified_warning", locale))
        lines.append("")

    # Risk flags
    if risk_flags:
        lines.append(t("draft_risk_flags", locale, flags=risk_flags))
        lines.append("")

    # Variants + Somali Translations + AI Recommendation (for owner in Telegram ONLY)
    lines.extend(format_variants_preview_lines(variants, locale))

    # DRY RUN notice
    if settings.dry_run:
        lines.append(t("dry_run_notice", locale))

    message_text = "\n".join(lines)
    keyboard = draft_approval_keyboard(draft_id)

    # If draft has media_path, send the photo cleanly without truncating variants
    media_path = draft.media_path
    msg = None
    if media_path and Path(media_path).exists():
        if len(message_text) <= 950:
            try:
                with open(media_path, "rb") as pf:
                    msg = await app.bot.send_photo(
                        chat_id=owner_chat_id,
                        photo=pf,
                        caption=message_text,
                        parse_mode=ParseMode.MARKDOWN,
                        reply_markup=keyboard,
                    )
            except Exception as photo_err:
                logger.warning("send_photo with markdown failed; retrying plain caption", error=str(photo_err))
                try:
                    with open(media_path, "rb") as pf:
                        msg = await app.bot.send_photo(
                            chat_id=owner_chat_id,
                            photo=pf,
                            caption=message_text,
                            parse_mode=None,
                            reply_markup=keyboard,
                        )
                except Exception as plain_err:
                    logger.warning("Failed to send draft photo", error=str(plain_err))
        else:
            # Long variants text: send photo first, then full text + buttons underneath
            try:
                with open(media_path, "rb") as pf:
                    await app.bot.send_photo(
                        chat_id=owner_chat_id,
                        photo=pf,
                        caption="📸 Sawirka qoraalka la socda (MADRIDISTA AI | @hamzezinson1)" if locale == "so" else "📸 Attached visual (MADRIDISTA AI | @hamzezinson1)",
                    )
            except Exception as photo_err:
                logger.warning("Failed to send standalone draft photo", error=str(photo_err))

    if msg is None:
        try:
            msg = await app.bot.send_message(
                chat_id=owner_chat_id,
                text=message_text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=keyboard,
            )
        except Exception:
            # Fallback if markdown parser fails due to unescaped chars in generated text
            msg = await app.bot.send_message(
                chat_id=owner_chat_id,
                text=message_text,
                parse_mode=None,
                reply_markup=keyboard,
            )

    # Store telegram_message_id so we can edit it later
    async with get_session() as session:
        draft = await _get_draft(session, draft_id)
        if draft:
            draft.telegram_message_id = msg.message_id
            draft.state = "PENDING_APPROVAL"
            await _audit(session, str(draft_id), "sent_to_owner", "VERIFIED", "PENDING_APPROVAL")
            await session.commit()


# ─────────────────────────────────────────────────────
# Callback: select variant (A / B / C)
# ─────────────────────────────────────────────────────

async def cb_select_variant(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    _, draft_id_str, variant = query.data.split("|")  # type: ignore[union-attr]
    draft_id = int(draft_id_str)

    # Store selection in user_data for follow-up steps
    context.user_data["pending_draft_id"] = draft_id  # type: ignore[union-attr]
    context.user_data["pending_variant"] = variant  # type: ignore[union-attr]

    keyboard = publish_timing_keyboard(draft_id, variant)
    await query.edit_message_reply_markup(reply_markup=keyboard)  # type: ignore[union-attr]
    await query.message.reply_text(  # type: ignore[union-attr]
        t("approve_confirm", loc, variant=variant), parse_mode=ParseMode.MARKDOWN
    )


# ─────────────────────────────────────────────────────
# Callback: Post Now
# ─────────────────────────────────────────────────────

async def cb_post_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    # Immediately answer callback with animated status popup
    await query.answer("⏳ Daabacaadda ayaa socota... Fadlan sug wax yar!", show_alert=False)
    loc = _locale(context)

    # Send instant visual loading message to Telegram chat
    progress_msg = await query.message.reply_text(
        "⏳ *Daabacaadda ayaa socota...*\n_Waxaan qoraalka u diraynaa Facebook Page & Story, fadlan sug wax yar..._ 🚀",
        parse_mode=ParseMode.MARKDOWN,
    )

    parts = query.data.split("|")  # type: ignore[union-attr]
    draft_id = int(parts[1])
    variant = parts[2]

    async with get_session() as session:
        # Check system kill switch or pause
        setting = (await session.execute(select(SettingsModel))).scalars().first()
        if setting:
            if setting.killed:
                try:
                    await progress_msg.delete()
                except Exception:
                    pass
                await query.message.reply_text(t("killed_status", loc))  # type: ignore[union-attr]
                return
            if setting.paused:
                try:
                    await progress_msg.delete()
                except Exception:
                    pass
                await query.message.reply_text(t("paused_status", loc))  # type: ignore[union-attr]
                return

        draft = await _get_draft(session, draft_id)
        if not draft:
            try:
                await progress_msg.delete()
            except Exception:
                pass
            await query.message.reply_text("❌ Draft not found.")  # type: ignore[union-attr]
            return

        if variant == "EDITED":
            chosen_text = draft.chosen_text or ""
        else:
            try:
                variants = json.loads(draft.variants_json)
            except (json.JSONDecodeError, TypeError):
                variants = {}

            chosen_text = variants.get(variant, {})
            if isinstance(chosen_text, dict):
                chosen_text = chosen_text.get("post_text", str(chosen_text))

        draft.chosen_variant = variant
        draft.chosen_text = chosen_text
        draft.state = "APPROVED"
        await _audit(session, str(draft_id), "approved", "PENDING_APPROVAL", "APPROVED",
                     f"variant={variant}")
        await session.commit()

        # Publish via FacebookClient (handles DRY_RUN simulation or real API)
        fb_client = FacebookClient()

        # Check if draft has an explicit user-uploaded or attached photo
        has_user_photo = bool(draft.media_path and Path(draft.media_path).exists())

        try:
            if has_user_photo:
                # User-uploaded photo/meme: publish watermarked photo to Feed AND Story!
                pub_res = await fb_client.publish_photo(caption=chosen_text, image_path=draft.media_path)
                try:
                    await fb_client.publish_story(image_path=draft.media_path)
                    logger.info("Published approved user photo to Facebook Story as well", draft_id=draft_id)
                except Exception as story_err:
                    logger.warning("Failed to publish approved photo to Facebook Story", error=str(story_err))
                media_path_to_save = draft.media_path
            else:
                # Text-only draft: Feed gets text only, Story gets generated quote card
                card_img_for_story = None
                try:
                    from app.services.image_branding import generate_branded_quote_card
                    card_img_for_story = generate_branded_quote_card(
                        quote_text=chosen_text,
                        headline="MADRIDISTA TAKE",
                    )
                except Exception as img_err:
                    logger.warning("Failed to generate quote card on approval", error=str(img_err))

                pub_res = await fb_client.publish_text(message=chosen_text)
                if card_img_for_story and Path(card_img_for_story).exists():
                    try:
                        await fb_client.publish_story(image_path=card_img_for_story)
                        logger.info("Published approved post branded image to Facebook Story", draft_id=draft_id)
                    except Exception as story_err:
                        logger.warning("Failed to publish approved post to Facebook Story", error=str(story_err))
                media_path_to_save = None
        except Exception as exc:
            logger.error("Failed to publish post to Facebook", draft_id=draft_id, error=str(exc))
            try:
                await progress_msg.edit_text(f"❌ Facebook publish error: {exc}")
            except Exception:
                await query.message.reply_text(f"❌ Facebook publish error: {exc}")  # type: ignore[union-attr]
            return

        post_id = str(pub_res.get("id") or pub_res.get("post_id") or f"fb_{draft_id}")
        permalink = pub_res.get("permalink_url") or f"https://www.facebook.com/{post_id}"

        # Record post in posts table
        post_record = PostModel(
            draft_id=draft.id,
            fb_post_id=post_id,
            permalink=permalink,
            message=chosen_text,
            media_path=media_path_to_save,
            published_at=datetime.now(timezone.utc),
        )
        session.add(post_record)
        draft.state = "PUBLISHED"
        audit_action = "published_dry_run" if settings.dry_run else "published"
        await _audit(session, str(draft_id), audit_action, "APPROVED", "PUBLISHED", f"fb_post_id={post_id}")
        await session.commit()

        # Delete progress indicator once finished
        try:
            await progress_msg.delete()
        except Exception:
            pass

    if settings.dry_run:
        await query.message.reply_text(  # type: ignore[union-attr]
            t("published_dry_run", loc, text=chosen_text[:200]),
            parse_mode=ParseMode.MARKDOWN,
        )
    else:
        await query.message.reply_text(  # type: ignore[union-attr]
            t("published_success", loc, permalink=permalink),
            parse_mode=ParseMode.MARKDOWN,
        )
    logger.info("Draft published successfully", draft_id=draft_id, variant=variant, post_id=post_id, dry_run=settings.dry_run)


# ─────────────────────────────────────────────────────
# Callback: Schedule (+30m / +2h / custom)
# ─────────────────────────────────────────────────────

async def cb_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    parts = query.data.split("|")  # type: ignore[union-attr]
    action = parts[0]   # sched_30m | sched_2h | sched_custom
    draft_id = int(parts[1])
    variant = parts[2]

    now = datetime.now(timezone.utc)
    if action == "sched_30m":
        scheduled_at = now + timedelta(minutes=30)
    elif action == "sched_2h":
        scheduled_at = now + timedelta(hours=2)
    else:
        # Custom: ask for time
        context.user_data["pending_draft_id"] = draft_id  # type: ignore[union-attr]
        context.user_data["pending_variant"] = variant  # type: ignore[union-attr]
        context.user_data["awaiting"] = AWAITING_SCHEDULE_TIME  # type: ignore[union-attr]
        await query.message.reply_text(  # type: ignore[union-attr]
            "📅 Type the schedule time in format: *YYYY-MM-DD HH:MM* (UTC)\nExample: `2026-11-29 20:00`",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    async with get_session() as session:
        # Check system kill switch or pause
        setting = (await session.execute(select(SettingsModel))).scalars().first()
        if setting:
            if setting.killed:
                await query.message.reply_text(t("killed_status", loc))  # type: ignore[union-attr]
                return
            if setting.paused:
                await query.message.reply_text(t("paused_status", loc))  # type: ignore[union-attr]
                return

        draft = await _get_draft(session, draft_id)
        if draft:
            if variant == "EDITED":
                chosen_text = draft.chosen_text or ""
            else:
                try:
                    variants = json.loads(draft.variants_json)
                except (json.JSONDecodeError, TypeError):
                    variants = {}
                chosen_text = variants.get(variant, {})
                if isinstance(chosen_text, dict):
                    chosen_text = chosen_text.get("post_text", str(chosen_text))

            draft.chosen_variant = variant
            draft.chosen_text = chosen_text
            draft.state = "SCHEDULED"
            draft.scheduled_at = scheduled_at
            await _audit(session, str(draft_id), "scheduled", "PENDING_APPROVAL", "SCHEDULED",
                         f"variant={variant}, time={scheduled_at.isoformat()}")
            await session.commit()

    time_str = scheduled_at.strftime("%Y-%m-%d %H:%M UTC")
    await query.message.reply_text(  # type: ignore[union-attr]
        t("scheduled_success", loc, time=time_str), parse_mode=ParseMode.MARKDOWN
    )
    logger.info("Draft scheduled", draft_id=draft_id, variant=variant, at=time_str)


# ─────────────────────────────────────────────────────
# Callback: Reject
# ─────────────────────────────────────────────────────

async def cb_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]

    async with get_session() as session:
        draft = await _get_draft(session, draft_id)
        if draft:
            prev = draft.state
            draft.state = "REJECTED"
            await _audit(session, str(draft_id), "rejected", prev, "REJECTED")
            await session.commit()

    await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await query.message.reply_text(t("rejected_success", loc))  # type: ignore[union-attr]
    logger.info("Draft rejected by owner", draft_id=draft_id)


# ─────────────────────────────────────────────────────
# Callback: Edit — start
# ─────────────────────────────────────────────────────

async def cb_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    context.user_data["awaiting"] = AWAITING_EDIT_TEXT  # type: ignore[union-attr]
    context.user_data["editing_draft_id"] = draft_id  # type: ignore[union-attr]

    await query.message.reply_text(  # type: ignore[union-attr]
        t("edit_prompt", loc), parse_mode=ParseMode.MARKDOWN
    )


# ─────────────────────────────────────────────────────
# Callback: Confirm / Cancel Edit
# ─────────────────────────────────────────────────────

async def cb_confirm_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    new_text = context.user_data.pop("pending_edit_text", None)  # type: ignore[union-attr]

    if not new_text:
        await query.message.reply_text("❌ No edited text found.")  # type: ignore[union-attr]
        return

    async with get_session() as session:
        draft = await _get_draft(session, draft_id)
        if draft:
            prev = draft.state
            draft.chosen_text = new_text
            draft.chosen_variant = "EDITED"
            draft.state = "PENDING_APPROVAL"
            await _audit(session, str(draft_id), "edited", prev, "PENDING_APPROVAL",
                         f"new_text_len={len(new_text)}")
            await session.commit()

    await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await query.message.reply_text(  # type: ignore[union-attr]
        t("edit_confirmed", loc), parse_mode=ParseMode.MARKDOWN
    )

    # Show final approval buttons with the edited text
    publish_kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚀 Post Now", callback_data=f"post_now|{draft_id}|EDITED"),
            InlineKeyboardButton("⏰ +30 min", callback_data=f"sched_30m|{draft_id}|EDITED"),
        ],
        [
            InlineKeyboardButton("❌ Reject", callback_data=f"reject|{draft_id}"),
        ],
    ])
    await query.message.reply_text(  # type: ignore[union-attr]
        f"📝 *Final Text:*\n\n{new_text}",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=publish_kb,
    )


async def cb_cancel_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    context.user_data.pop("awaiting", None)  # type: ignore[union-attr]
    context.user_data.pop("editing_draft_id", None)  # type: ignore[union-attr]
    context.user_data.pop("pending_edit_text", None)  # type: ignore[union-attr]

    await query.message.reply_text(t("edit_cancelled", loc))  # type: ignore[union-attr]


# ─────────────────────────────────────────────────────
# Callback: Back to draft (from timing selector)
# ─────────────────────────────────────────────────────

async def cb_back_to_draft(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    keyboard = draft_approval_keyboard(draft_id)
    await query.edit_message_reply_markup(reply_markup=keyboard)  # type: ignore[union-attr]


# ─────────────────────────────────────────────────────
# Callback: Request photo attachment
# ─────────────────────────────────────────────────────

async def cb_attach_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    context.user_data["awaiting"] = "AWAITING_PHOTO"  # type: ignore[union-attr]
    context.user_data["photo_draft_id"] = draft_id  # type: ignore[union-attr]

    await query.message.reply_text(  # type: ignore[union-attr]
        t("photo_prompt", loc), parse_mode=ParseMode.MARKDOWN
    )


# ─────────────────────────────────────────────────────
# Callback: Regenerate
# ─────────────────────────────────────────────────────

async def cb_regenerate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    draft_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await query.message.reply_text(t("regenerate_started", loc))  # type: ignore[union-attr]

    if not settings.gemini_api_key or settings.gemini_api_key == "your_gemini_api_key":
        logger.warning("Regenerate skipped: GEMINI_API_KEY not configured", draft_id=draft_id)
        return

    from app.clients.gemini import GeminiClient
    from app.services.content import ContentEngine
    from app.services.facts import FactsPacket

    async with get_session() as session:
        old_draft = await _get_draft(session, draft_id)
        if not old_draft:
            return
        facts_pkt = FactsPacket.model_validate_json(old_draft.facts_json)
        post_type = old_draft.post_type
        media_path = old_draft.media_path
        old_draft.state = "REJECTED"
        await _audit(session, str(draft_id), "regenerated_replaced", "PENDING_APPROVAL", "REJECTED")

        engine = ContentEngine(gemini_client=GeminiClient())
        new_draft = await engine.generate_draft(
            session,
            post_type=post_type,
            facts=facts_pkt,
            media_path=media_path,
        )
        new_draft_id = new_draft.id

    await send_draft_to_owner(
        context.application,
        new_draft_id,
        owner_chat_id=settings.owner_chat_id,
        locale=loc,
    )


# ─────────────────────────────────────────────────────
# Text message router (edit / schedule text input)
# ─────────────────────────────────────────────────────

async def handle_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route plain text messages during active conversation states."""
    loc = _locale(context)
    awaiting = context.user_data.get("awaiting")  # type: ignore[union-attr]

    if awaiting == AWAITING_EDIT_TEXT:
        new_text = update.message.text.strip()  # type: ignore[union-attr]
        draft_id = context.user_data.get("editing_draft_id")  # type: ignore[union-attr]
        context.user_data["pending_edit_text"] = new_text  # type: ignore[union-attr]
        context.user_data.pop("awaiting", None)  # type: ignore[union-attr]

        from app.telegram_bot.keyboards import edit_confirm_keyboard
        await update.message.reply_text(  # type: ignore[union-attr]
            t("edit_preview", loc, text=new_text),
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=edit_confirm_keyboard(draft_id),
        )

    elif awaiting == AWAITING_SCHEDULE_TIME:
        time_str = update.message.text.strip()  # type: ignore[union-attr]
        draft_id = context.user_data.get("pending_draft_id")  # type: ignore[union-attr]
        variant = context.user_data.get("pending_variant", "A")  # type: ignore[union-attr]
        context.user_data.pop("awaiting", None)  # type: ignore[union-attr]

        try:
            scheduled_at = datetime.strptime(time_str, "%Y-%m-%d %H:%M").replace(
                tzinfo=timezone.utc
            )
            now = datetime.now(timezone.utc)
            if scheduled_at <= now + timedelta(minutes=10):
                await update.message.reply_text(  # type: ignore[union-attr]
                    "❌ Waqtiga ugu yaraan 10 daqiiqo mustaqbalka ah noqdo. Dib u isku day.",
                    parse_mode=ParseMode.MARKDOWN,
                )
                return
            if scheduled_at > now + timedelta(days=30):
                await update.message.reply_text(  # type: ignore[union-attr]
                    "❌ Waqtiga ugu badan 30 maalmood ayuu yahay. Dib u isku day.",
                    parse_mode=ParseMode.MARKDOWN,
                )
                return

            async with get_session() as session:
                draft = await _get_draft(session, draft_id)
                if draft:
                    try:
                        variants = json.loads(draft.variants_json)
                    except (json.JSONDecodeError, TypeError):
                        variants = {}
                    chosen_text = variants.get(variant, {})
                    if isinstance(chosen_text, dict):
                        chosen_text = chosen_text.get("post_text", str(chosen_text))
                    draft.chosen_variant = variant
                    draft.chosen_text = chosen_text
                    draft.state = "SCHEDULED"
                    draft.scheduled_at = scheduled_at
                    await _audit(
                        session, str(draft_id), "scheduled", "PENDING_APPROVAL", "SCHEDULED",
                        f"variant={variant}, time={scheduled_at.isoformat()}"
                    )
                    await session.commit()

            await update.message.reply_text(  # type: ignore[union-attr]
                t("scheduled_success", loc, time=scheduled_at.strftime("%Y-%m-%d %H:%M UTC")),
                parse_mode=ParseMode.MARKDOWN,
            )
        except ValueError:
            await update.message.reply_text(  # type: ignore[union-attr]
                "❌ Qaab qalad ah. Isticmaal: `YYYY-MM-DD HH:MM`\nMisaalo: `2026-11-29 20:00`",
                parse_mode=ParseMode.MARKDOWN,
            )

    elif awaiting == AWAITING_REPLY_EDIT_TEXT:
        new_text = update.message.text.strip()  # type: ignore[union-attr]
        reply_id = context.user_data.pop("editing_reply_id", None)  # type: ignore[union-attr]
        context.user_data.pop("awaiting", None)  # type: ignore[union-attr]

        if not reply_id:
            return

        async with get_session() as session:
            r_res = await session.execute(select(ReplyModel).where(ReplyModel.id == reply_id))
            reply = r_res.scalars().first()
            if reply:
                reply.reply_text = new_text
                await session.commit()

        from app.telegram_bot.keyboards import reply_approval_keyboard
        await update.message.reply_text(  # type: ignore[union-attr]
            f"{t('reply_edit_confirmed', loc)}\n\n\"{new_text}\"",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=reply_approval_keyboard(reply_id),
        )

    else:
        # Natural-language prompt from owner WITHOUT needing any /post command!
        user_text = (update.message.text or "").strip()  # type: ignore[union-attr]
        if len(user_text) < 3:
            await update.message.reply_text(  # type: ignore[union-attr]
                "👋 Fariin ama fikrad i soo qor (tusaale: _'Ar maanta Real Madrid waa laga badiyay ee post qosol ah ka samee'_) ama sawir toos ii soo dir!"
            )
            return

        wait_msg = await update.message.reply_text(  # type: ignore[union-attr]
            "🤖 *Fariintaada waan fahmay!* Waxaan kuugu diyaarinayaa 3 nooc oo post ah (oo leh turjumaad & talada AI-ga)... ⏳",
            parse_mode=ParseMode.MARKDOWN,
        )

        try:
            from app.services.content import ContentEngine
            from app.services.facts import FactsService

            lower_txt = user_text.lower()
            no_image_phrases = ("sawir la'aan", "ha ku darin sawir", "qoraal kaliya", "no image", "text only")
            explicit_no_img = any(p in lower_txt for p in no_image_phrases)
            wants_design = (not explicit_no_img) and any(k in lower_txt for k in ("design", "card", "kaadh"))
            wants_visual_img = (not explicit_no_img) and (not wants_design) and any(
                k in lower_txt for k in ("sawir", "meme", "photo", "picture", "image")
            )

            async with get_session() as session:
                facts_pkt = await FactsService().build_facts_packet(session)

            facts_pkt.owner_notes.append(user_text)
            draft_id: int

            if wants_visual_img:
                from app.services.visual_meme import obtain_visual_meme
                from app.clients.gemini import GeminiClient

                async with get_session() as session:
                    visual_res = await obtain_visual_meme(session=session, topic=user_text, mode="auto")
                    await session.commit()

                if visual_res and visual_res.image_path.exists():
                    try:
                        v_resp, _ = await GeminiClient().generate_image_post_variants(
                            image_path=visual_res.image_path,
                            user_instruction=user_text,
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
                        async with get_session() as session:
                            new_draft = DraftModel(
                                post_type="PHOTO_POST",
                                state="PENDING_APPROVAL",
                                media_path=str(visual_res.image_path),
                                facts_json=json.dumps({"source": visual_res.source, "owner_notes": user_text}),
                                variants_json=json.dumps(variants_dict),
                            )
                            session.add(new_draft)
                            await session.commit()
                            draft_id = new_draft.id
                    except Exception:
                        wants_visual_img = False
                else:
                    wants_visual_img = False

            if not wants_visual_img:
                async with get_session() as session:
                    draft = await ContentEngine().generate_draft(
                        session,
                        post_type="OWNER_IDEA",
                        facts=facts_pkt,
                        extra_context={"idea_text": user_text},
                        run_llm_verifier=False,
                    )
                    if wants_design:
                        try:
                            from app.services.image_branding import generate_branded_quote_card
                            v_data = json.loads(draft.variants_json or "{}")
                            q_text = v_data.get("A", {}).get("post_text", "HALA MADRID")
                            card = generate_branded_quote_card(quote_text=q_text, headline="MADRIDISTA TAKE")
                            draft.media_path = str(card)
                            draft.post_type = "PHOTO_POST"
                            await session.commit()
                        except Exception as card_err:
                            logger.warning("Failed to attach requested design card", error=str(card_err))
                    draft_id = draft.id

            await send_draft_to_owner(
                context.application,
                draft_id,
                owner_chat_id=settings.owner_chat_id,
                locale=loc,
            )
            try:
                await wait_msg.delete()
            except Exception:
                pass
        except Exception as exc:
            logger.error("Natural language prompt post creation failed", error=str(exc))
            await update.message.reply_text(f"❌ Qalad ayaa dhacay: {exc}")  # type: ignore[union-attr]


# ─────────────────────────────────────────────────────
# Comment reply callbacks
# ─────────────────────────────────────────────────────

async def cb_reply_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Approve and publish a drafted comment reply."""
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    reply_id = int(query.data.split("|")[1])  # type: ignore[union-attr]

    async with get_session() as session:
        setting = (await session.execute(select(SettingsModel))).scalars().first()
        if setting:
            if setting.killed:
                await query.message.reply_text(t("killed_status", loc))  # type: ignore[union-attr]
                return
            if setting.paused:
                await query.message.reply_text(t("paused_status", loc))  # type: ignore[union-attr]
                return

        r_res = await session.execute(select(ReplyModel).where(ReplyModel.id == reply_id))
        reply = r_res.scalars().first()
        if not reply or reply.state == "PUBLISHED":
            return

        c_res = await session.execute(select(CommentModel).where(CommentModel.id == reply.comment_id))
        comment = c_res.scalars().first()
        if not comment:
            return

        fb_client = FacebookClient()
        try:
            pub_res = await fb_client.reply_to_comment(
                comment_id=comment.fb_comment_id,
                message=reply.reply_text,
            )
        except Exception as exc:
            logger.error("Failed to post comment reply to Facebook", reply_id=reply_id, error=str(exc))
            await query.message.reply_text(f"❌ Facebook reply failed: {exc}")  # type: ignore[union-attr]
            return

        reply.state = "PUBLISHED"
        reply.published_at = datetime.now(timezone.utc)
        reply.fb_reply_id = str(pub_res.get("id") or f"rep_{reply.id}")
        comment.is_replied = True
        await _audit(
            session, str(reply_id), "reply_published", "PENDING_APPROVAL", "PUBLISHED",
            f"fb_reply_id={reply.fb_reply_id}"
        )
        await session.commit()

    await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await query.message.reply_text(t("reply_published", loc), parse_mode=ParseMode.MARKDOWN)  # type: ignore[union-attr]
    logger.info("Comment reply published", reply_id=reply_id, fb_reply_id=reply.fb_reply_id)


async def cb_reply_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Skip drafting/publishing a reply to this comment."""
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    reply_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    async with get_session() as session:
        r_res = await session.execute(select(ReplyModel).where(ReplyModel.id == reply_id))
        reply = r_res.scalars().first()
        if reply:
            reply.state = "SKIPPED"
            await _audit(session, str(reply_id), "reply_skipped", "PENDING_APPROVAL", "SKIPPED")
            await session.commit()

    await query.edit_message_reply_markup(reply_markup=None)  # type: ignore[union-attr]
    await query.message.reply_text(t("reply_skipped", loc), parse_mode=ParseMode.MARKDOWN)  # type: ignore[union-attr]
    logger.info("Comment reply skipped", reply_id=reply_id)


async def cb_reply_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Prompt owner to edit the comment reply text."""
    query = update.callback_query
    await query.answer()
    loc = _locale(context)

    reply_id = int(query.data.split("|")[1])  # type: ignore[union-attr]
    context.user_data["awaiting"] = AWAITING_REPLY_EDIT_TEXT  # type: ignore[union-attr]
    context.user_data["editing_reply_id"] = reply_id  # type: ignore[union-attr]

    await query.message.reply_text(t("reply_edit_prompt", loc), parse_mode=ParseMode.MARKDOWN)  # type: ignore[union-attr]
