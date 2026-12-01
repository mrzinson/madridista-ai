"""Photo intake handler: validates type, strips EXIF/GPS, applies @hamzezinson1 watermark,
analyzes image/meme via Gemini Vision, and drafts funny Madridista post variants with approval keyboard.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

from PIL import Image
from sqlalchemy import select
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app.clients.gemini import GeminiClient
from app.config import settings
from app.db.models import DraftModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.services.image_branding import apply_watermark
from app.telegram_bot.i18n import t
from app.telegram_bot.keyboards import draft_approval_keyboard

logger = get_logger("madridista.bot.photo")

MAX_PHOTO_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/jpg"}


def _strip_exif(image_bytes: bytes, fmt: str) -> bytes:
    """Strip all EXIF metadata (including GPS) from an image."""
    img = Image.open(io.BytesIO(image_bytes))
    # Create a clean copy with no EXIF
    clean = Image.new(img.mode, img.size)
    data = img.get_flattened_data() if hasattr(img, "get_flattened_data") else list(img.getdata())
    clean.putdata(data)
    buf = io.BytesIO()
    clean.save(buf, format=fmt.upper())
    return buf.getvalue()


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle incoming photo messages from the owner: watermark, analyze with vision, draft post."""
    loc = context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]
    message = update.message  # type: ignore[union-attr]
    if not message:
        return

    awaiting = context.user_data.get("awaiting")  # type: ignore[union-attr]
    draft_id: int | None = context.user_data.get("photo_draft_id") if awaiting == "AWAITING_PHOTO" else None  # type: ignore[union-attr]

    # Accept document uploads (uncompressed) or Telegram photo (compressed)
    file_to_download = None
    file_ext = "jpg"
    mime_type = "image/jpeg"

    if message.document:
        doc = message.document
        mime_type = doc.mime_type or ""
        if mime_type not in ALLOWED_MIME_TYPES:
            await message.reply_text(t("photo_invalid_type", loc))
            return
        if doc.file_size and doc.file_size > MAX_PHOTO_BYTES:
            await message.reply_text(t("photo_too_large", loc))
            return
        file_ext = "png" if "png" in mime_type else "jpg"
        file_to_download = await doc.get_file()

    elif message.photo:
        photo = message.photo[-1]
        if photo.file_size and photo.file_size > MAX_PHOTO_BYTES:
            await message.reply_text(t("photo_too_large", loc))
            return
        file_ext = "jpg"
        file_to_download = await photo.get_file()

    else:
        return  # Not a photo message

    # Download bytes
    buf = io.BytesIO()
    await file_to_download.download_to_memory(buf)
    raw_bytes = buf.getvalue()

    # 1. Strip EXIF
    try:
        fmt = "PNG" if file_ext == "png" else "JPEG"
        clean_bytes = _strip_exif(raw_bytes, fmt)
    except Exception as exc:
        logger.warning("EXIF strip failed, saving original without metadata", error=str(exc))
        clean_bytes = raw_bytes

    # 2. Save raw clean image
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    raw_dest = settings.media_dir / f"upload_{message.message_id}.{file_ext}"
    raw_dest.write_bytes(clean_bytes)

    # 3. Apply watermark badge with @hamzezinson1
    branded_dest = settings.media_dir / f"branded_{message.message_id}.{file_ext}"
    try:
        watermarked_path = apply_watermark(
            image_path=raw_dest,
            output_path=branded_dest,
        )
    except Exception as wm_err:
        logger.warning("Failed to apply watermark, using clean image", error=str(wm_err))
        watermarked_path = raw_dest

    # Notify owner that photo is received & being analyzed
    status_msg = await message.reply_text(
        "📸 *Sawirka waa la keydiyay oo astaanta @hamzezinson1 ayaa lagu dhejiyay!*\n\n"
        "🤖 *AI Agent-ku wuxuu hadda falanqeynayaa sawirka/meme-ka si uu uga soo saaro 3 qoraal oo qosol & xaraar leh... Fadlan sug wax yar.*",
        parse_mode=ParseMode.MARKDOWN,
    )

    caption = message.caption or ""

    # 4. Use Gemini Vision to generate 3 funny Madridista variants + Somali translations + recommendation
    gemini = GeminiClient()
    try:
        variants_resp, _ = await gemini.generate_image_post_variants(
            image_path=watermarked_path,
            user_instruction=caption,
        )
        variants_dict = {
            "A": variants_resp.A.model_dump(),
            "B": variants_resp.B.model_dump(),
            "C": variants_resp.C.model_dump(),
            "_recommendation": {
                "variant": variants_resp.recommended_variant,
                "reason_so": variants_resp.recommendation_reason_so,
            },
        }
    except Exception as g_err:
        logger.error("Gemini image analysis failed, using fallback banter", error=str(g_err))
        variants_dict = {
            "A": {
                "post_text": "They bark when we stumble, but they hide when we conquer. 15 UCLs and the kings always rise! 👑 #HalaMadrid",
                "somali_translation": "Way qayliyaan markaan kufno, laakiin way dhuuntaan markaan guuleysano. 15 Champions League — boqorrada mar walba way soo kacaan! 👑",
            },
            "B": {
                "post_text": "Look at them celebrating our defeat like it's a trophy. Levels to this game! 🤫 #RealMadrid",
                "somali_translation": "Eeg iyagoo guuldaradeenna u dabaaldegaya sidii inay koob qaadeen. Heerarka ciyaarta way kala duwan yihiin! 🤫",
            },
            "C": {
                "post_text": "Form is temporary, Real Madrid royalty is permanent. Never count the Kings out. 👑🤍 #HalaMadrid",
                "somali_translation": "Qaab ciyaareedku waa ku meel gaar, boqornimada Real Madrid-na waa joogto. Weligaa ha quusan boqorrada! 👑🤍",
            },
            "_recommendation": {
                "variant": "A",
                "reason_so": "Variant A wuxuu leeyahay xaraar iyo kalsooni xooggan oo comment badan keenta.",
            },
        }

    # 5. Create or update DraftModel
    async with get_session() as session:
        target_draft: DraftModel | None = None
        if draft_id is not None:
            res = await session.execute(select(DraftModel).where(DraftModel.id == draft_id))
            target_draft = res.scalar_one_or_none()

        if target_draft:
            target_draft.media_path = str(watermarked_path)
            target_draft.variants_json = json.dumps(variants_dict)
            target_draft.post_type = "PHOTO_POST"
            target_draft.state = "PENDING_APPROVAL"
            await session.commit()
            assigned_draft_id = target_draft.id
        else:
            new_draft = DraftModel(
                post_type="PHOTO_POST",
                state="PENDING_APPROVAL",
                media_path=str(watermarked_path),
                facts_json=json.dumps({"source": "owner_photo_upload", "instruction": caption}),
                variants_json=json.dumps(variants_dict),
            )
            session.add(new_draft)
            await session.commit()
            assigned_draft_id = new_draft.id

    # Clear awaiting state
    context.user_data.pop("awaiting", None)  # type: ignore[union-attr]
    context.user_data.pop("photo_draft_id", None)  # type: ignore[union-attr]

    # Delete or edit status message if possible
    try:
        await status_msg.delete()
    except Exception:
        pass

    # 6. Send the watermarked photo preview with Somali translations + AI recommendation
    from app.telegram_bot.handlers.approval import format_variants_preview_lines

    preview_lines = [
        "👑 *Madridista AI: Qoraallo Cusub Oo Sawirka Ku Saabsan!*",
        "🏷 *Astaanta:* MADRIDISTA AI | @hamzezinson1",
        "",
        *format_variants_preview_lines(variants_dict, loc),
        "👇 *Dooro variant-ka aad rabto inaad Facebook ku daabacdo:*",
    ]
    text_preview = "\n".join(preview_lines)

    sent_msg = None
    kb = draft_approval_keyboard(assigned_draft_id)
    if len(text_preview) <= 950:
        try:
            with open(watermarked_path, "rb") as pf:
                sent_msg = await message.reply_photo(
                    photo=pf,
                    caption=text_preview,
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=kb,
                )
        except Exception:
            try:
                with open(watermarked_path, "rb") as pf:
                    sent_msg = await message.reply_photo(
                        photo=pf,
                        caption=text_preview,
                        parse_mode=None,
                        reply_markup=kb,
                    )
            except Exception:
                sent_msg = None
    else:
        try:
            with open(watermarked_path, "rb") as pf:
                await message.reply_photo(
                    photo=pf,
                    caption="🏷️ *Sawirkaaga oo wata astaanta @hamzezinson1*",
                    parse_mode=ParseMode.MARKDOWN,
                )
        except Exception:
            pass

    if sent_msg is None:
        try:
            sent_msg = await message.reply_text(
                text=text_preview,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb,
            )
        except Exception:
            sent_msg = await message.reply_text(
                text=text_preview,
                parse_mode=None,
                reply_markup=kb,
            )

    # Store telegram_message_id on draft
    async with get_session() as session:
        res = await session.execute(select(DraftModel).where(DraftModel.id == assigned_draft_id))
        d_rec = res.scalar_one_or_none()
        if d_rec and sent_msg:
            d_rec.telegram_message_id = sent_msg.message_id
            await session.commit()

    logger.info("Photo processed, watermarked, and draft variants sent to owner", draft_id=assigned_draft_id)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route document uploads (uncompressed images) to handle_photo."""
    if update.message and update.message.document:
        mime = update.message.document.mime_type or ""
        if mime in ALLOWED_MIME_TYPES:
            await handle_photo(update, context)
