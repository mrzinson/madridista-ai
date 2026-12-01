"""Visual Meme & AI Image Sourcing Service for Madridista AI.

Provides two ways to obtain genuine, non-text-card visual images:
1. Social media football / Real Madrid memes via Reddit meme-api.com
2. Custom AI-generated visual memes via Pollinations.ai (prompt-crafted by Gemini)

All downloaded/generated images are validated with Pillow, stripped of metadata,
and stamped with the MADRIDISTA AI | @hamzezinson1 watermark badge.
"""

from __future__ import annotations

import hashlib
import io
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote
from uuid import uuid4

import httpx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.gemini import GeminiClient
from app.config import settings
from app.db.models import AuditLogModel
from app.logging_conf import get_logger
from app.services.image_branding import apply_watermark

logger = get_logger("madridista.services.visual_meme")

MEME_SUBREDDITS = ["realmadrid", "footballmemes", "soccermemes", "soccercirclejerk"]
VALID_IMAGE_EXTS = (".jpg", ".jpeg", ".png")


@dataclass
class VisualMemeResult:
    """Result returned after sourcing and watermarking a visual meme/image."""

    image_path: Path
    source: str  # "ai_image" | "social_meme" | "meme_card"
    title: str = ""
    origin_url: str = ""


def _validate_and_save_clean_image(
    raw_bytes: bytes,
    prefix: str = "raw_meme",
    crop_bottom_ratio: float = 0.0,
) -> Path:
    """Verify image bytes with Pillow, convert to RGB JPEG (stripping EXIF), and save."""
    im = Image.open(io.BytesIO(raw_bytes))
    im.verify()
    # Re-open after verify() before converting/saving
    im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    if 0.0 < crop_bottom_ratio < 0.25 and im.height > 100:
        keep_h = int(im.height * (1.0 - crop_bottom_ratio))
        im = im.crop((0, 0, im.width, keep_h))
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    dest = settings.media_dir / f"{prefix}_{uuid4().hex[:8]}.jpg"
    im.save(dest, format="JPEG", quality=92)
    return dest


async def _is_meme_used(session: Optional[AsyncSession], url: str) -> bool:
    """Check AuditLogModel to avoid repeating the same social meme URL."""
    if session is None or not url:
        return False
    url_hash = hashlib.md5(url.encode("utf-8")).hexdigest()
    res = await session.execute(
        select(AuditLogModel).where(
            AuditLogModel.entity_type == "social_meme",
            AuditLogModel.entity_id == url_hash,
        )
    )
    return res.scalars().first() is not None


async def _mark_meme_used(session: Optional[AsyncSession], url: str, title: str = "") -> None:
    """Record a social meme URL in AuditLogModel so it is not reused."""
    if session is None or not url:
        return
    url_hash = hashlib.md5(url.encode("utf-8")).hexdigest()
    session.add(
        AuditLogModel(
            entity_type="social_meme",
            entity_id=url_hash,
            action="fetched",
            new_state="USED",
            details=f"{title[:150]} | {url[:200]}",
        )
    )


async def fetch_social_meme(
    session: Optional[AsyncSession] = None,
    subreddits: Optional[list[str]] = None,
) -> Optional[VisualMemeResult]:
    """Fetch a fresh, safe Real Madrid or football meme from social media and watermark it."""
    subs = list(subreddits or MEME_SUBREDDITS)
    # Prefer r/realmadrid first, then shuffle other football meme subs
    first = [subs[0]] if subs else []
    rest = subs[1:] if len(subs) > 1 else []
    random.shuffle(rest)
    ordered_subs = first + rest

    headers = {"User-Agent": "MadridistaAI/2.0 (Real Madrid Fan Page)"}
    async with httpx.AsyncClient(headers=headers, timeout=12.0, follow_redirects=True) as client:
        for sub in ordered_subs:
            try:
                resp = await client.get(f"https://meme-api.com/gimme/{sub}/10")
                if resp.status_code != 200:
                    continue
                memes = resp.json().get("memes", [])
                random.shuffle(memes)
                for item in memes:
                    if item.get("nsfw") or item.get("spoiler"):
                        continue
                    img_url = str(item.get("url", "")).strip()
                    if not img_url.lower().endswith(VALID_IMAGE_EXTS):
                        continue
                    if await _is_meme_used(session, img_url):
                        continue

                    img_resp = await client.get(img_url)
                    if img_resp.status_code != 200 or len(img_resp.content) < 5000:
                        continue

                    try:
                        clean_path = _validate_and_save_clean_image(img_resp.content, prefix="social_raw")
                        watermarked = apply_watermark(clean_path)
                        title = str(item.get("title", "")).strip()
                        await _mark_meme_used(session, img_url, title=title)
                        logger.info("Fetched and watermarked social media meme", subreddit=sub, title=title[:80])
                        return VisualMemeResult(
                            image_path=watermarked,
                            source="social_meme",
                            title=title,
                            origin_url=str(item.get("postLink") or img_url),
                        )
                    except Exception as img_exc:
                        logger.debug("Skipping invalid social meme image", url=img_url, error=str(img_exc))
                        continue
            except Exception as sub_exc:
                logger.warning("Failed to query meme subreddit", subreddit=sub, error=str(sub_exc))
                continue

    return None


async def craft_ai_visual_prompt(topic: str = "") -> str:
    """Use Gemini text model to turn a Real Madrid topic/idea into a clean, single-subject Flux prompt."""
    default_prompt = (
        "Cute 3D Pixar style royal white lion wearing a golden king crown resting one paw on a classic white soccer ball "
        "inside a glowing football stadium at night, clean cinematic lighting, crisp focus, no text, no words"
    )
    clean_topic = (topic or "").strip()
    if not clean_topic:
        clean_topic = random.choice([
            "A royal white lion wearing a golden crown sitting proudly beside a golden Champions League trophy on green pitch",
            "A dramatic golden king crown resting on top of a crisp white football under glowing stadium floodlights at night",
            "A funny 3D cartoon white cat wearing sunglasses sitting on a golden throne with a football under stadium lights",
            "A gleaming golden trophy surrounded by celebratory white and gold confetti inside a dramatic night stadium",
        ])

    try:
        gemini = GeminiClient()
        client = gemini._get_client()
        sys_msg = (
            "Convert the football/Real Madrid topic into a SIMPLE, ULTRA-CLEAN visual image prompt (under 30 words) for Flux AI.\n"
            "CRITICAL RULES SO THE IMAGE IS NEVER MESSY OR DISTORTED:\n"
            "1. Focus on ONE clear single subject (e.g., a 3D Pixar royal white lion, a golden crown on a soccer ball, a cartoon king cat, a glowing silver trophy, or an empty dramatic night stadium).\n"
            "2. NEVER include crowds of people, multiple human faces, hands holding complex things, or real player portraits (those look distorted).\n"
            "3. NEVER include any text, words, letters, numbers, scoreboards, or logos.\n"
            "4. Style: Clean 3D Pixar / polished digital illustration, centered composition, sharp focus.\n"
            "Output ONLY the clean image prompt."
        )
        resp = await client.aio.models.generate_content(
            model=gemini.model,
            contents=f"{sys_msg}\n\nTopic: {clean_topic[:250]}",
        )
        crafted = (resp.text or "").strip().strip('"').strip("'")
        if crafted and len(crafted) > 10:
            return f"{crafted}, clean centered single subject, sharp focus, no text, no words, no crowd"
    except Exception as exc:
        logger.debug("Gemini visual prompt crafting fell back to default", error=str(exc))

    return default_prompt


async def generate_ai_visual_image(topic: str = "") -> Optional[VisualMemeResult]:
    """Generate a crisp Flux AI visual image via Pollinations.ai and apply the @hamzezinson1 watermark."""
    prompt = await craft_ai_visual_prompt(topic)
    encoded_prompt = quote(prompt, safe="")
    seed = random.randint(1000, 999999)
    url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=1080&height=1080&model=flux&nologo=true&seed={seed}"

    try:
        async with httpx.AsyncClient(timeout=35.0, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                logger.warning("Pollinations AI image generation non-200", status=resp.status_code)
                return None

            # Crop bottom 6% to cleanly remove any Pollinations corner badge before stamping our watermark
            clean_path = _validate_and_save_clean_image(
                resp.content,
                prefix="ai_raw",
                crop_bottom_ratio=0.06,
            )
            watermarked = apply_watermark(clean_path)
            logger.info("Generated and watermarked Flux AI visual image", path=str(watermarked))
            return VisualMemeResult(
                image_path=watermarked,
                source="ai_image",
                title=topic[:120] if topic else prompt[:120],
                origin_url=url,
            )
    except Exception as exc:
        logger.warning("AI visual image generation failed", error=str(exc))
        return None


async def obtain_visual_meme(
    session: Optional[AsyncSession] = None,
    topic: str = "",
    mode: str = "auto",
) -> Optional[VisualMemeResult]:
    """Obtain a genuine visual meme/image (AI-generated or from social media), never a text card.

    Args:
        session: Optional DB session for deduplicating social media memes.
        topic: Topic or owner note to guide AI visual generation.
        mode: 'ai', 'social', or 'auto' (prefers AI if custom topic given, else prefers real social memes with Flux fallback).
    """
    if mode == "ai":
        res = await generate_ai_visual_image(topic)
        if res:
            return res
        return await fetch_social_meme(session=session)

    if mode == "social":
        res = await fetch_social_meme(session=session)
        if res:
            return res
        return await generate_ai_visual_image(topic)

    # Auto mode: if owner gave a specific custom topic, craft a clean Flux AI visual; otherwise prefer real viral memes (~70%)
    prefer_ai = bool(topic and topic.strip()) or (random.random() < 0.30)
    if prefer_ai:
        res = await generate_ai_visual_image(topic)
        if res:
            return res
        return await fetch_social_meme(session=session)
    else:
        res = await fetch_social_meme(session=session)
        if res:
            return res
        return await generate_ai_visual_image(topic)
