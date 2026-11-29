"""Autonomous Viral News & Rumors Reaction Engine for Madridista AI.

Fetches live Real Madrid news and rumors from trusted feeds (Football España, Managing Madrid),
filters out already-covered stories, generates high-engagement anti-AI-slop Madridista reactions
via Gemini, and autonomously publishes them to Facebook with optional branded visual quote cards.
"""

from __future__ import annotations

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from telegram.constants import ParseMode

from app.clients.facebook import FacebookClient
from app.clients.gemini import GeminiClient, load_persona_prompt
from app.config import settings
from app.db.models import AuditLogModel, DraftModel, PostModel
from app.logging_conf import get_logger
from app.services.image_branding import generate_branded_quote_card

logger = get_logger("madridista.services.news_engine")

NEWS_FEEDS = [
    {
        "source": "Football España",
        "url": "https://www.football-espana.net/category/real-madrid/feed",
        "type": "rss",
    },
    {
        "source": "Managing Madrid",
        "url": "https://www.managingmadrid.com/rss/index.xml",
        "type": "atom",
    },
]


@dataclass
class NewsStory:
    title: str
    summary: str
    link: str
    source: str
    published_at: Optional[datetime] = None

    @property
    def story_id(self) -> str:
        """Deterministic hash of normalized title."""
        clean = re.sub(r"[^a-zA-Z0-9]", "", self.title.lower())
        return hashlib.md5(clean.encode("utf-8")).hexdigest()


def clean_html(raw_html: str) -> str:
    """Strip HTML tags and unescape HTML entities."""
    if not raw_html:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_html)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


async def fetch_latest_news() -> list[NewsStory]:
    """Fetch recent news stories from configured Real Madrid feeds."""
    stories: list[NewsStory] = []
    headers = {"User-Agent": "MadridistaAI/2.0 (Fan Page Daemon)"}

    async with httpx.AsyncClient(headers=headers, timeout=10.0, follow_redirects=True) as client:
        for feed in NEWS_FEEDS:
            try:
                resp = await client.get(feed["url"])
                if resp.status_code != 200:
                    logger.warning("News feed fetch non-200", url=feed["url"], status=resp.status_code)
                    continue

                if feed["type"] == "rss":
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:10]:
                        t_elem = item.find("title")
                        l_elem = item.find("link")
                        d_elem = item.find("description")
                        if t_elem is None or not t_elem.text:
                            continue
                        title = clean_html(t_elem.text)
                        link = l_elem.text.strip() if l_elem is not None and l_elem.text else ""
                        summary = clean_html(d_elem.text if d_elem is not None and d_elem.text else "")
                        stories.append(
                            NewsStory(
                                title=title,
                                summary=summary,
                                link=link,
                                source=feed["source"],
                            )
                        )
                elif feed["type"] == "atom":
                    root = ET.fromstring(resp.text)
                    ns = {"atom": "http://www.w3.org/2005/Atom"}
                    for entry in root.findall("atom:entry", ns)[:10]:
                        t_elem = entry.find("atom:title", ns)
                        l_elem = entry.find("atom:link", ns)
                        c_elem = entry.find("atom:content", ns) or entry.find("atom:summary", ns)
                        if t_elem is None or not t_elem.text:
                            continue
                        title = clean_html(t_elem.text)
                        link = l_elem.attrib.get("href", "") if l_elem is not None else ""
                        summary = clean_html(c_elem.text if c_elem is not None and c_elem.text else "")
                        stories.append(
                            NewsStory(
                                title=title,
                                summary=summary,
                                link=link,
                                source=feed["source"],
                            )
                        )
            except Exception as exc:
                logger.warning("Failed to parse news feed", url=feed["url"], error=str(exc))

    logger.info("Fetched candidate news stories", count=len(stories))
    return stories


async def filter_uncovered_stories(session: AsyncSession, stories: list[NewsStory]) -> list[NewsStory]:
    """Filter out news stories that have already been published or audited."""
    if not stories:
        return []

    uncovered: list[NewsStory] = []
    for story in stories:
        # Check audit log for story hash
        res = await session.execute(
            select(AuditLogModel).where(
                AuditLogModel.entity_type == "news_story",
                AuditLogModel.entity_id == story.story_id,
            )
        )
        if res.scalars().first() is not None:
            continue
        uncovered.append(story)

    return uncovered


class NewsEngine:
    """Coordinates fetching, drafting, and publishing Real Madrid viral news reactions."""

    def __init__(self, gemini_client: Optional[GeminiClient] = None, fb_client: Optional[FacebookClient] = None) -> None:
        self.gemini = gemini_client or GeminiClient()
        self.fb = fb_client or FacebookClient()

    async def generate_reaction_post(self, story: NewsStory) -> str:
        """Generate a punchy, anti-AI-slop Madridista reaction using Gemini."""
        prompt = (
            f"You are Madridista AI: an openly-AI, passionate Real Madrid fan page admin.\n"
            f"BREAKING REAL MADRID NEWS / RUMOR:\n"
            f"Source: {story.source}\n"
            f"Headline: {story.title}\n"
            f"Summary: {story.summary}\n\n"
            f"Write an engaging, viral, anti-AI-slop Facebook post reacting to this news story.\n\n"
            f"STRICT FORMATTING & STYLE RULES:\n"
            f"1. Short punchy lines with natural line breaks (NO giant walls of text).\n"
            f"2. Raw Madridista fan perspective: opinionated, witty, emotional, banter-filled.\n"
            f"3. Zero corporate/AI slop clichés (do NOT say 'It remains to be seen', 'Only time will tell', 'Thrilling chapter', 'Buckle up').\n"
            f"4. If it's a transfer rumor or injury, give a direct take (support the player, roast the media, or roast rivals if relevant).\n"
            f"5. End with a sharp thought or question to provoke fan comments.\n"
            f"6. Max 2 emojis total. Max 2 hashtags (#HalaMadrid or #RealMadrid).\n"
            f"7. Language: English only.\n"
        )
        client = self.gemini._get_client()
        response = await client.aio.models.generate_content(
            model=self.gemini.model,
            contents=prompt,
        )
        text = response.text.strip()
        # Clean any accidental code block quotes or markdown wrappers
        if text.startswith("```") and text.endswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:-1]).strip()
        return text

    async def process_and_publish_next_breaking_story(
        self,
        session: AsyncSession,
        bot_app: Any = None,
    ) -> Optional[PostModel]:
        """Fetch news, find the freshest uncovered story, react to it, and publish."""
        all_stories = await fetch_latest_news()
        uncovered = await filter_uncovered_stories(session, all_stories)

        if not uncovered:
            logger.info("NewsEngine: No new uncovered breaking stories found")
            return None

        story = uncovered[0]
        logger.info("NewsEngine: Selected breaking story for publishing", headline=story.title, source=story.source)

        # 1. Generate reaction text
        reaction_text = await self.generate_reaction_post(story)
        if not reaction_text:
            logger.warning("NewsEngine: Generated reaction text was empty, skipping")
            return None

        # 2. 50/50 chance or visual card if headline is punchy
        import random
        card_img: Optional[Path] = None
        if random.random() < 0.5:
            try:
                card_img = generate_branded_quote_card(
                    quote_text=reaction_text,
                    headline="BREAKING REPORT",
                )
            except Exception as img_err:
                logger.warning("Failed to generate quote card for news, falling back to text", error=str(img_err))

        # 3. Publish to Facebook (Feed and Story)
        if card_img and Path(card_img).exists():
            pub_res = await self.fb.publish_photo(caption=reaction_text, image_path=card_img)
            media_path = str(card_img)
            try:
                await self.fb.publish_story(image_path=card_img)
                logger.info("News breaking post also published to Facebook Story")
            except Exception as story_err:
                logger.warning("Failed to publish news post to Facebook Story", error=str(story_err))
        else:
            pub_res = await self.fb.publish_text(message=reaction_text)
            media_path = None

        post_id = str(pub_res.get("id") or pub_res.get("post_id") or f"fb_news_{story.story_id[:8]}")
        permalink = pub_res.get("permalink_url") or f"https://www.facebook.com/{post_id}"

        # 4. Save Draft and Post records
        import json
        draft = DraftModel(
            post_type="BREAKING_NEWS",
            state="PUBLISHED",
            facts_json=json.dumps({"headline": story.title, "source": story.source, "link": story.link}),
            variants_json=json.dumps({"A": {"post_text": reaction_text}}),
            chosen_variant="A",
            chosen_text=reaction_text,
            media_path=media_path,
        )
        session.add(draft)
        await session.flush()

        post_record = PostModel(
            draft_id=draft.id,
            fb_post_id=post_id,
            permalink=permalink,
            message=reaction_text,
            media_path=media_path,
            published_at=datetime.now(timezone.utc),
        )
        session.add(post_record)

        # Mark story as covered in audit log
        audit = AuditLogModel(
            entity_type="news_story",
            entity_id=story.story_id,
            action="published",
            new_state="PUBLISHED",
            details=json.dumps({"headline": story.title, "source": story.source, "fb_post_id": post_id}),
        )
        session.add(audit)
        await session.commit()

        logger.info("NewsEngine: Successfully published news reaction post", post_id=post_id, headline=story.title)

        # 5. Notify owner on Telegram
        if bot_app is not None and settings.owner_chat_id:
            has_img_tag = " 🖼️ [Sawir Leh]" if card_img else ""
            notify_text = (
                f"🚨 *WAR DEG DEG AH: Real Madrid News Auto-Post!*{has_img_tag}\n\n"
                f"📰 *Cinwaanka:* {story.title}\n"
                f"🌐 *Isha:* {story.source}\n\n"
                f"📝 *Qoraalka La Daabacay:*\n{reaction_text}\n\n"
                f"🔗 [Ka Eeg Facebook]({permalink})"
            )
            try:
                if card_img and Path(card_img).exists():
                    with open(card_img, "rb") as photo_fh:
                        await bot_app.bot.send_photo(
                            chat_id=settings.owner_chat_id,
                            photo=photo_fh,
                            caption=notify_text[:1024],
                            parse_mode=ParseMode.MARKDOWN,
                        )
                else:
                    await bot_app.bot.send_message(
                        chat_id=settings.owner_chat_id,
                        text=notify_text,
                        parse_mode=ParseMode.MARKDOWN,
                    )
            except Exception:
                await bot_app.bot.send_message(
                    chat_id=settings.owner_chat_id,
                    text=notify_text,
                )

        return post_record
