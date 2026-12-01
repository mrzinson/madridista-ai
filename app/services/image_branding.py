"""Image Branding & Watermarking Engine for Madridista AI.

Applies clean, modern Real Madrid-themed watermarks to existing images
and generates high-engagement 1080x1080 quote/stat cards.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from app.config import settings
from app.logging_conf import get_logger

logger = get_logger("madridista.services.image_branding")

# Colors (Real Madrid Royal Theme)
COLOR_GOLD = (235, 178, 42)        # #EBB22A
COLOR_WHITE = (255, 255, 255)
COLOR_OFFWHITE = (220, 225, 235)
COLOR_DARK_BG = (11, 19, 43)        # #0B132B Deep Navy
COLOR_CARD_SURFACE = (20, 30, 60)   # Slightly lighter navy
COLOR_WATERMARK_BG = (10, 15, 30, 200)

OUTPUT_MEDIA_DIR = Path(settings.media_dir)


def _get_font(size: int, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Safely obtain a standard TrueType font across Windows & Linux or fallback cleanly."""
    font_names = [
        "arialbd.ttf" if bold else "arial.ttf",
        "segoeuib.ttf" if bold else "segoeui.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
        "LiberationSans-Bold.ttf" if bold else "LiberationSans-Regular.ttf",
    ]
    search_dirs = [
        Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts",
        Path("/usr/share/fonts/truetype/dejavu"),
        Path("/usr/share/fonts/truetype/liberation"),
        Path("/usr/share/fonts"),
    ]
    for font_dir in search_dirs:
        if not font_dir.exists():
            continue
        for fn in font_names:
            fp = font_dir / fn
            if fp.exists():
                try:
                    return ImageFont.truetype(str(fp), size)
                except Exception:
                    pass
    # Pillow 10+ supports size parameter on load_default
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def apply_watermark(
    image_path: Path | str,
    output_path: Optional[Path | str] = None,
    brand_text: str = "MADRIDISTA AI",
) -> Path:
    """Stamp a sleek, semi-transparent watermark badge on an existing image.

    Places the badge at the bottom-right corner with Real Madrid Gold accents.
    """
    src_path = Path(image_path)
    if not src_path.exists():
        raise FileNotFoundError(f"Source image not found: {src_path}")

    OUTPUT_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = (
        Path(output_path)
        if output_path
        else OUTPUT_MEDIA_DIR / f"watermarked_{uuid4().hex[:8]}_{src_path.name}"
    )

    with Image.open(src_path).convert("RGBA") as base_img:
        width, height = base_img.size

        # Create overlay layer for transparency
        overlay = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        # Scale badge size based on image resolution
        badge_font_size = max(16, int(height * 0.028))
        font_main = _get_font(badge_font_size, bold=True)
        font_sub = _get_font(max(10, int(badge_font_size * 0.65)), bold=False)

        main_text = brand_text.upper()
        sub_text = "HALA MADRID 👑  @hamzezinson1"

        # Measure text using textbbox
        main_bbox = draw.textbbox((0, 0), main_text, font=font_main)
        sub_bbox = draw.textbbox((0, 0), sub_text, font=font_sub)

        text_w = max(main_bbox[2] - main_bbox[0], sub_bbox[2] - sub_bbox[0])
        pad_x = int(badge_font_size * 0.8)
        pad_y = int(badge_font_size * 0.5)

        badge_w = text_w + (pad_x * 2) + int(badge_font_size * 0.6)
        badge_h = (main_bbox[3] - main_bbox[1]) + (sub_bbox[3] - sub_bbox[1]) + (pad_y * 2) + 6

        # Position at bottom-right
        margin = max(15, int(width * 0.025))
        bx1 = width - badge_w - margin
        by1 = height - badge_h - margin
        bx2 = bx1 + badge_w
        by2 = by1 + badge_h

        # Rounded rectangle background
        draw.rounded_rectangle([bx1, by1, bx2, by2], radius=10, fill=COLOR_WATERMARK_BG)

        # Gold accent indicator line on left of badge
        line_x = bx1 + 6
        draw.rounded_rectangle([line_x, by1 + 6, line_x + 3, by2 - 6], radius=2, fill=(*COLOR_GOLD, 230))

        # Text coordinates
        tx = bx1 + pad_x + 6
        ty1 = by1 + pad_y
        ty2 = ty1 + (main_bbox[3] - main_bbox[1]) + 4

        draw.text((tx, ty1), main_text, font=font_main, fill=(*COLOR_WHITE, 240))
        draw.text((tx, ty2), sub_text, font=font_sub, fill=(*COLOR_GOLD, 220))

        # Composite and save as RGB JPEG
        combined = Image.alpha_composite(base_img, overlay).convert("RGB")
        combined.save(dest_path, format="JPEG", quality=92)

    logger.info("Watermark badge applied successfully", dest=str(dest_path))
    return dest_path


def generate_branded_quote_card(
    quote_text: str,
    headline: str = "MADRIDISTA TAKE",
    output_path: Optional[Path | str] = None,
) -> Path:
    """Generate a clean 1080x1080 Real Madrid aesthetic visual quote card.

    Ideal for viral Facebook posts, Instagram feed, and story sharing.
    """
    OUTPUT_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = (
        Path(output_path)
        if output_path
        else OUTPUT_MEDIA_DIR / f"quote_card_{uuid4().hex[:8]}.jpg"
    )

    size = 1080
    img = Image.new("RGB", (size, size), COLOR_DARK_BG)
    draw = ImageDraw.Draw(img)

    # 1. Subtle background design: Gradient / Surface card box
    margin = 50
    card_box = [margin, margin, size - margin, size - margin]
    draw.rounded_rectangle(card_box, radius=24, fill=COLOR_CARD_SURFACE)

    # Gold corner accents
    border_gold = COLOR_GOLD
    draw.rounded_rectangle(card_box, radius=24, outline=border_gold, width=3)

    # Top Brand Ribbon
    font_badge = _get_font(26, bold=True)
    font_head = _get_font(22, bold=False)

    draw.text((margin + 40, margin + 40), "👑 REAL MADRID", font=font_badge, fill=COLOR_GOLD)
    draw.text((margin + 40, margin + 78), headline.upper(), font=font_head, fill=COLOR_OFFWHITE)

    # Top decorative line
    draw.line(
        [(margin + 40, margin + 120), (size - margin - 40, margin + 120)],
        fill=(50, 70, 110),
        width=2,
    )

    # 2. Main Quote Text (Wrap nicely across lines)
    quote_font_size = 42 if len(quote_text) > 160 else 52
    font_quote = _get_font(quote_font_size, bold=True)

    # Wrap text
    words = quote_text.split()
    lines: list[str] = []
    current_line: list[str] = []
    max_w = size - (margin * 2) - 100

    for word in words:
        test_line = " ".join(current_line + [word])
        bbox = draw.textbbox((0, 0), test_line, font=font_quote)
        if (bbox[2] - bbox[0]) <= max_w:
            current_line.append(word)
        else:
            if current_line:
                lines.append(" ".join(current_line))
            current_line = [word]
    if current_line:
        lines.append(" ".join(current_line))

    # Calculate vertical center
    line_h = int(quote_font_size * 1.35)
    total_text_h = len(lines) * line_h
    start_y = max(margin + 160, int((size - total_text_h) / 2) - 30)

    # Draw quote marks
    font_quotes = _get_font(80, bold=True)
    draw.text((margin + 30, start_y - 60), "“", font=font_quotes, fill=(*COLOR_GOLD, 160))

    for i, line in enumerate(lines[:8]):  # Cap at 8 lines to maintain beauty
        draw.text((margin + 45, start_y + (i * line_h)), line, font=font_quote, fill=COLOR_WHITE)

    # 3. Bottom Footer: Madridista AI Logo & Social Brand
    foot_y = size - margin - 90
    draw.line(
        [(margin + 40, foot_y - 15), (size - margin - 40, foot_y - 15)],
        fill=(50, 70, 110),
        width=2,
    )

    font_foot_brand = _get_font(28, bold=True)
    font_foot_sub = _get_font(18, bold=False)

    draw.text((margin + 40, foot_y), "MADRIDISTA AI  |  @hamzezinson1", font=font_foot_brand, fill=COLOR_WHITE)
    draw.text((margin + 40, foot_y + 35), "Follow for daily banter, debates & news 🤍", font=font_foot_sub, fill=COLOR_GOLD)

    img.save(dest_path, format="JPEG", quality=95)
    logger.info("Branded quote card created", path=str(dest_path))
    return dest_path


def generate_branded_meme_card(
    quote_text: str,
    headline: str = "REAL MADRID BANTER",
    tagline: str = "FACT OF THE DAY 🤫",
    output_path: Optional[Path | str] = None,
) -> Path:
    """Generate a high-contrast, viral meme card with bold punchlines and Real Madrid styling."""
    OUTPUT_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest_path = (
        Path(output_path)
        if output_path
        else OUTPUT_MEDIA_DIR / f"meme_card_{uuid4().hex[:8]}.jpg"
    )

    size = 1080
    # Bold deep navy background
    img = Image.new("RGB", (size, size), (12, 16, 28))
    draw = ImageDraw.Draw(img)

    margin = 45
    card_box = [margin, margin, size - margin, size - margin]
    draw.rounded_rectangle(card_box, radius=28, fill=(22, 28, 48), outline=COLOR_GOLD, width=4)

    # Top Meme Ribbon Header
    draw.rounded_rectangle(
        [margin + 20, margin + 25, size - margin - 20, margin + 115],
        radius=16,
        fill=(10, 14, 26),
    )
    font_head = _get_font(32, bold=True)
    font_tag = _get_font(20, bold=False)

    draw.text((margin + 45, margin + 38), f"🎭 {headline.upper()}", font=font_head, fill=COLOR_GOLD)
    draw.text((margin + 45, margin + 78), tagline.upper(), font=font_tag, fill=COLOR_OFFWHITE)

    # Central Meme Area: Clean meme quote with bold typography
    font_size = 46 if len(quote_text) > 130 else 56
    font_quote = _get_font(font_size, bold=True)
    words = quote_text.split()
    lines = []
    current = []
    max_w = size - (margin * 2) - 120
    for w in words:
        test = " ".join(current + [w])
        bbox = draw.textbbox((0, 0), test, font=font_quote)
        if (bbox[2] - bbox[0]) <= max_w:
            current.append(w)
        else:
            if current:
                lines.append(" ".join(current))
            current = [w]
    if current:
        lines.append(" ".join(current))

    line_h = int(font_size * 1.35)
    total_h = len(lines) * line_h
    start_y = max(margin + 160, int((size - total_h) / 2) - 30)

    # Draw meme text with subtle black drop shadow for punchiness
    for i, line in enumerate(lines[:7]):
        ly = start_y + (i * line_h)
        # Drop shadow
        draw.text((margin + 62, ly + 3), line, font=font_quote, fill=(0, 0, 0))
        # Main text
        draw.text((margin + 60, ly), line, font=font_quote, fill=COLOR_WHITE)

    # Footer
    foot_y = size - margin - 90
    draw.line(
        [(margin + 40, foot_y - 15), (size - margin - 40, foot_y - 15)],
        fill=(50, 70, 110),
        width=2,
    )
    font_foot = _get_font(28, bold=True)
    font_sub = _get_font(18, bold=False)
    draw.text((margin + 40, foot_y), "MADRIDISTA AI  |  @hamzezinson1", font=font_foot, fill=COLOR_WHITE)
    draw.text((margin + 40, foot_y + 35), "15 Champions Leagues • Kings of Europe 👑🤍", font=font_sub, fill=COLOR_GOLD)

    img.save(dest_path, format="JPEG", quality=95)
    logger.info("Branded meme card created", path=str(dest_path))
    return dest_path
