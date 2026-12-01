"""Google Gemini API client using the official google-genai SDK.

Supports structured JSON output, temperature control, daily quota caps,
exponential backoff retries, and optional Google Search grounding.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.logging_conf import get_logger

logger = get_logger("madridista.clients.gemini")


class GeminiError(Exception):
    """Base error for GeminiClient."""


class GeminiQuotaExceededError(GeminiError):
    """Raised when daily Gemini call cap is reached."""


class GeminiTransientError(GeminiError):
    """Raised on transient API failures eligible for retry."""


class DraftVariant(BaseModel):
    post_text: str = Field(description="The ready-to-publish English Facebook post text.")
    somali_translation: str = Field(
        default="",
        description="Accurate, natural Somali translation of post_text for the Page owner to preview in Telegram only (never published to Facebook).",
    )
    facts_used: list[str] = Field(
        default_factory=list,
        description="List of specific facts from FACTS_PACKET referenced in this variant.",
    )
    risk_flags: list[str] = Field(
        default_factory=list,
        description="Any potential policy, sensitivity, or uncertainty flags.",
    )


class GeneratedVariantsResponse(BaseModel):
    A: DraftVariant
    B: DraftVariant
    C: DraftVariant
    recommended_variant: str = Field(
        default="A",
        description="Which variant ('A', 'B', or 'C') the AI recommends as best for engagement.",
    )
    recommendation_reason_so: str = Field(
        default="",
        description="Brief 1-2 sentence advice in Somali explaining why the owner should pick the recommended variant.",
    )


class VerifierResponse(BaseModel):
    supported: bool = Field(
        description="True only if every factual claim in the post is supported by FACTS_PACKET."
    )
    unsupported_claims: list[str] = Field(
        default_factory=list,
        description="List of claims not supported by FACTS_PACKET.",
    )
    safety_issues: list[str] = Field(
        default_factory=list,
        description="Any hate speech, injury jokes, betting, or policy violations.",
    )


class CommentAnalysisResponse(BaseModel):
    category: str = Field(
        description="One of: 'praise', 'question', 'banter', 'spam', 'abuse', or 'other'."
    )
    should_reply: bool = Field(
        description="True if we should draft a friendly Madridista fan reply, False for spam, abuse, hate, or nonsense."
    )
    reply_text: Optional[str] = Field(
        default=None,
        description="If should_reply is True: a short, witty, in-character Real Madrid fan reply in English. Max 1 emoji, no hashtags, under 150 characters.",
    )


def load_persona_prompt(path: Optional[Path] = None) -> str:
    """Load system instruction from prompts/persona.md."""
    target = path or Path("prompts/persona.md")
    if target.exists():
        return target.read_text(encoding="utf-8").strip()
    return (
        "You are Madridista AI: an openly-AI, die-hard Real Madrid fan running an unofficial "
        "fan page. Use ONLY facts from FACTS_PACKET. Return structured JSON variants A, B, and C."
    )


class DailyQuotaTracker:
    """Tracks Gemini API calls per UTC day."""

    def __init__(self, max_calls_per_day: int = 50) -> None:
        self.max_calls_per_day = max_calls_per_day
        self._current_date: date = datetime.now(timezone.utc).date()
        self._count: int = 0
        self._lock = asyncio.Lock()

    async def check_and_increment(self) -> int:
        async with self._lock:
            today = datetime.now(timezone.utc).date()
            if today != self._current_date:
                self._current_date = today
                self._count = 0
            if self._count >= self.max_calls_per_day:
                raise GeminiQuotaExceededError(
                    f"Daily Gemini cap reached ({self._count}/{self.max_calls_per_day})"
                )
            self._count += 1
            return self._count

    @property
    def calls_today(self) -> int:
        if datetime.now(timezone.utc).date() != self._current_date:
            return 0
        return self._count


class GeminiClient:
    """Typed async wrapper around google-genai SDK."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        max_calls_per_day: Optional[int] = None,
        enable_grounding: Optional[bool] = None,
        client: Any = None,
        quota_tracker: Optional[DailyQuotaTracker] = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else settings.gemini_api_key
        self.model = model or settings.gemini_model
        self.enable_grounding = (
            enable_grounding if enable_grounding is not None else settings.enable_grounding
        )
        self.quota = quota_tracker or DailyQuotaTracker(
            max_calls_per_day or settings.gemini_max_calls_per_day
        )
        self._client = client

    def _get_client(self) -> genai.Client:
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    @retry(
        retry=retry_if_exception_type(GeminiTransientError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=16),
        reraise=True,
    )
    async def _call_generate(
        self,
        contents: Any,
        config: types.GenerateContentConfig,
    ) -> Any:
        await self.quota.check_and_increment()
        client = self._get_client()
        try:
            return await client.aio.models.generate_content(
                model=self.model,
                contents=contents,
                config=config,
            )
        except Exception as exc:
            msg = str(exc).lower()
            if "429" in msg or "rate" in msg or "unavailable" in msg or "503" in msg or "timeout" in msg:
                logger.warning("Gemini transient error, retrying", error=str(exc))
                raise GeminiTransientError(str(exc)) from exc
            logger.error("Gemini API error", error=str(exc))
            raise GeminiError(str(exc)) from exc

    async def generate_variants(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.9,
    ) -> tuple[GeneratedVariantsResponse, list[str]]:
        """Generate A/B/C structured post variants. Returns (variants, grounding_sources)."""
        sys_prompt = system_instruction or load_persona_prompt()
        tools = []
        if self.enable_grounding:
            tools.append(types.Tool(google_search=types.GoogleSearch()))

        config = types.GenerateContentConfig(
            system_instruction=sys_prompt,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=GeneratedVariantsResponse,
            tools=tools if tools else None,
        )

        response = await self._call_generate(prompt, config)
        grounding_sources = self._extract_grounding_sources(response)

        if getattr(response, "parsed", None) is not None and isinstance(
            response.parsed, GeneratedVariantsResponse
        ):
            return response.parsed, grounding_sources

        return GeneratedVariantsResponse.model_validate_json(response.text), grounding_sources

    async def generate_image_post_variants(
        self,
        image_path: Path | str,
        user_instruction: Optional[str] = None,
        system_instruction: Optional[str] = None,
        temperature: float = 0.9,
    ) -> tuple[GeneratedVariantsResponse, list[str]]:
        """Analyze an image or meme and generate 3 hilarious, anti-AI-slop Madridista post variants."""
        import mimetypes
        img_path = Path(image_path)
        if not img_path.exists():
            raise FileNotFoundError(f"Image not found at {img_path}")

        mime_type, _ = mimetypes.guess_type(str(img_path))
        mime_type = mime_type or "image/jpeg"
        image_bytes = img_path.read_bytes()

        prompt = (
            "You are Madridista AI: an openly-AI, witty, sarcastic, unapologetically passionate Real Madrid superfan page admin.\n"
            "Analyze this uploaded image/meme thoroughly.\n"
            f"OWNER'S NOTE/CAPTION INSTRUCTION: {user_instruction or 'None provided - analyze the meme/photo and write a funny Madridista take'}\n\n"
            "TASKS:\n"
            "1. Inspect the visual content (e.g. memes about rivals like Barca, dogs with crests, match results, player celebrations, trophies, banter).\n"
            "2. Generate 3 DISTINCT post variants (A, B, C) in ENGLISH for Facebook:\n"
            "   - Variant A: Sarcastic roast / banter mocking rivals or laughing at the situation with supreme Madridista confidence.\n"
            "   - Variant B: Pure comedy, relatable fan shitpost, memes, sharp humor.\n"
            "   - Variant C: Passionate Real Madrid mentality / remontada spirit / defiant Bernabéu pride.\n"
            "3. STRICT STYLE RULES:\n"
            "   - Short punchy lines with line breaks (NO corporate walls of text).\n"
            "   - Raw fan tone: funny, hilarious, witty, banter-loaded.\n"
            "   - Max 2 emojis total per variant.\n"
            "   - Max 2 hashtags (#HalaMadrid or #RealMadrid).\n"
            "   - post_text MUST be in English only.\n"
            "4. SOMALI TRANSLATION & AI RECOMMENDATION (FOR OWNER IN TELEGRAM ONLY):\n"
            "   - For EACH variant (A, B, C), provide an accurate natural Somali translation in `somali_translation`.\n"
            "   - Pick your favorite variant ('A', 'B', or 'C') in `recommended_variant` and explain why in natural Somali in `recommendation_reason_so`.\n"
        )

        sys_prompt = system_instruction or load_persona_prompt()
        image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
        contents = [image_part, prompt]

        config = types.GenerateContentConfig(
            system_instruction=sys_prompt,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=GeneratedVariantsResponse,
        )

        response = await self._call_generate(contents, config)
        grounding_sources = self._extract_grounding_sources(response)

        if getattr(response, "parsed", None) is not None and isinstance(
            response.parsed, GeneratedVariantsResponse
        ):
            return response.parsed, grounding_sources

        return GeneratedVariantsResponse.model_validate_json(response.text), grounding_sources

    async def verify_claims(
        self,
        post_text: str,
        facts_json: str,
    ) -> VerifierResponse:
        """Verify at temperature=0 that every claim in post_text is backed by FACTS_PACKET."""
        prompt = (
            "You are a strict fact-checking verifier. Compare the POST_TEXT against FACTS_PACKET.\n"
            "List ANY factual claim (scorer, minute, stat, injury, quote, lineup, transfer, score) "
            "that is NOT explicitly present in FACTS_PACKET.\n"
            "Jokes, metaphors, and general fan emotions are allowed as long as they do not assert "
            "unverified facts.\n"
            "Also flag any safety issues (hate speech, slurs, injury/death jokes, betting promo).\n\n"
            f"FACTS_PACKET:\n{facts_json}\n\n"
            f"POST_TEXT:\n{post_text}\n"
        )
        config = types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=VerifierResponse,
        )

        response = await self._call_generate(prompt, config)
        if getattr(response, "parsed", None) is not None and isinstance(
            response.parsed, VerifierResponse
        ):
            return response.parsed

        return VerifierResponse.model_validate_json(response.text)

    async def analyze_comment(
        self,
        comment_text: str,
        post_text: str,
    ) -> CommentAnalysisResponse:
        """Classify a Facebook comment and draft a Madridista fan reply if appropriate."""
        prompt = (
            "You are Madridista AI — the witty, sarcastic, unapologetically passionate Real Madrid superfan page.\n"
            "Analyze this comment on one of our Facebook posts and roast, debate, or celebrate accordingly.\n\n"
            f"OUR FACEBOOK POST:\n\"{post_text}\"\n\n"
            f"USER'S COMMENT:\n\"{comment_text}\"\n\n"
            "Tasks:\n"
            "1. Classify the comment into: 'praise', 'question', 'banter', 'spam', 'abuse', or 'other'.\n"
            "2. Decide if we should reply: Set should_reply=true for almost ALL fan comments (emojis, banter, rival trolling, praise, questions, greetings, reactions). Set should_reply=false ONLY for automated bot spam, crypto/scam links, or explicit hateful profanity.\n"
            "3. If should_reply is true, draft a sharp, funny, banter-loaded Madridista reply:\n"
            "   - Strictly in English.\n"
            "   - Under 160 characters.\n"
            "   - Max 1 emoji.\n"
            "   - ZERO hashtags.\n"
            "   - Banter & Persona Rules:\n"
            "     * Rival fans (Barca, Man City, Arsenal, Atleti): Hit back with swagger and cold facts (15 UCLs, Negreira, 115 charges, Bernabéu remontadas). Roast their arguments playfully.\n"
            "     * Fellow Madridistas: Celebrate the glory, chant Hala Madrid, hype up our stars (Vini, Bellingham, Mbappé).\n"
            "     * Emoji-only or short comments: Give a witty Madridista one-liner matching the vibe.\n"
            "     * Never be hateful or swear — elite banter makes people laugh while proving them wrong.\n"
        )
        config = types.GenerateContentConfig(
            temperature=0.7,
            response_mime_type="application/json",
            response_schema=CommentAnalysisResponse,
        )

        response = await self._call_generate(prompt, config)
        if getattr(response, "parsed", None) is not None and isinstance(
            response.parsed, CommentAnalysisResponse
        ):
            return response.parsed

        return CommentAnalysisResponse.model_validate_json(response.text)

    @staticmethod
    def _extract_grounding_sources(response: Any) -> list[str]:
        """Extract grounding URLs if Google Search grounding was used."""
        sources: list[str] = []
        try:
            candidates = getattr(response, "candidates", None) or []
            for cand in candidates:
                meta = getattr(cand, "grounding_metadata", None)
                if not meta:
                    continue
                chunks = getattr(meta, "grounding_chunks", None) or []
                for ch in chunks:
                    web = getattr(ch, "web", None)
                    if web and getattr(web, "uri", None):
                        title = getattr(web, "title", "") or web.uri
                        sources.append(f"{title}: {web.uri}")
        except Exception:
            pass
        return sources
