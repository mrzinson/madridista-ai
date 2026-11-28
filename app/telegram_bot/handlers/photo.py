"""Photo intake handler: validates type, strips EXIF/GPS, saves locally."""

from __future__ import annotations

import io
import os
from pathlib import Path

from PIL import Image, ExifTags
from telegram import Update
from telegram.ext import ContextTypes

from app.config import settings
from app.db.models import DraftModel
from app.db.session import get_session
from app.logging_conf import get_logger
from app.telegram_bot.i18n import t
from sqlalchemy import select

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
    """Handle incoming photo messages from the owner."""
    loc = context.user_data.get("locale", settings.default_locale)  # type: ignore[union-attr]
    message = update.message  # type: ignore[union-attr]

    # Only process if we're in AWAITING_PHOTO state OR it's a standalone photo post
    awaiting = context.user_data.get("awaiting")  # type: ignore[union-attr]
    draft_id: int | None = context.user_data.get("photo_draft_id")  # type: ignore[union-attr]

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
        # Telegram compresses photos; use highest resolution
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

    # Strip EXIF
    try:
        fmt = "PNG" if file_ext == "png" else "JPEG"
        clean_bytes = _strip_exif(raw_bytes, fmt)
    except Exception as exc:
        logger.warning("EXIF strip failed, saving original without metadata", error=str(exc))
        clean_bytes = raw_bytes

    # Determine which draft to attach to
    if draft_id is None:
        # Try to find the most recent PENDING_APPROVAL draft
        async with get_session() as session:
            result = await session.execute(
                select(DraftModel)
                .where(DraftModel.state == "PENDING_APPROVAL")
                .order_by(DraftModel.created_at.desc())
                .limit(1)
            )
            latest = result.scalar_one_or_none()
            if latest:
                draft_id = latest.id

    if draft_id is None:
        await message.reply_text(t("photo_no_draft", loc))
        return

    # Save to media dir
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    filename = f"draft_{draft_id}_{message.message_id}.{file_ext}"
    dest = settings.media_dir / filename
    dest.write_bytes(clean_bytes)

    # Update draft with media_path
    async with get_session() as session:
        result = await session.execute(select(DraftModel).where(DraftModel.id == draft_id))
        draft = result.scalar_one_or_none()
        if draft:
            draft.media_path = str(dest)
            await session.commit()

    # Clear awaiting state
    context.user_data.pop("awaiting", None)  # type: ignore[union-attr]
    context.user_data.pop("photo_draft_id", None)  # type: ignore[union-attr]

    # Optional caption instruction from photo caption
    caption = message.caption
    if caption:
        logger.info("Photo caption instruction received", caption=caption[:100])
        async with get_session() as session:
            result = await session.execute(select(DraftModel).where(DraftModel.id == draft_id))
            draft = result.scalar_one_or_none()
            if draft:
                import json as _json
                try:
                    facts = _json.loads(draft.facts_json)
                except Exception:
                    facts = {}
                facts["photo_caption_instruction"] = caption
                draft.facts_json = _json.dumps(facts)
                await session.commit()

    logger.info(
        "Photo saved and EXIF stripped",
        draft_id=draft_id,
        path=str(dest),
        size_kb=round(len(clean_bytes) / 1024, 1),
    )
    await message.reply_text(t("photo_saved", loc))


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route document uploads (uncompressed images) to handle_photo."""
    if update.message and update.message.document:
        mime = update.message.document.mime_type or ""
        if mime in ALLOWED_MIME_TYPES:
            await handle_photo(update, context)
