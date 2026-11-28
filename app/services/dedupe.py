"""Deduplication service using rapidfuzz against recent posts and drafts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import PostModel
from app.logging_conf import get_logger

logger = get_logger("madridista.services.dedupe")


@dataclass
class DedupeResult:
    is_duplicate: bool
    max_similarity: float
    reason: str = ""


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _opener(text: str, word_count: int = 4) -> str:
    words = _normalize(text).split()
    return " ".join(words[:word_count])


def check_similarity(
    candidate_text: str,
    recent_texts: Sequence[str],
    threshold: float | None = None,
) -> DedupeResult:
    """Compare candidate_text against recent_texts using rapidfuzz."""
    thresh = threshold if threshold is not None else settings.limits.similarity_threshold
    norm_cand = _normalize(candidate_text)
    cand_opener = _opener(candidate_text)

    max_sim = 0.0
    for prev in recent_texts:
        if not prev:
            continue
        norm_prev = _normalize(prev)
        sim = fuzz.token_set_ratio(norm_cand, norm_prev) / 100.0
        if sim > max_sim:
            max_sim = sim
        if sim >= thresh:
            return DedupeResult(
                is_duplicate=True,
                max_similarity=sim,
                reason=f"Too similar ({sim:.2f} >= {thresh:.2f}) to a recent post.",
            )

        # Opener repetition check (first 4 words identical on non-trivial openers)
        prev_opener = _opener(prev)
        if cand_opener and len(cand_opener.split()) >= 3 and cand_opener == prev_opener:
            return DedupeResult(
                is_duplicate=True,
                max_similarity=max(max_sim, 0.85),
                reason=f"Repeated opener detected: '{cand_opener}'.",
            )

    return DedupeResult(is_duplicate=False, max_similarity=max_sim)


async def get_recent_post_texts(
    session: AsyncSession, limit: int | None = None
) -> list[str]:
    """Fetch the last N published post texts from SQLite."""
    lookback = limit or settings.limits.similarity_lookback_posts
    res = await session.execute(
        select(PostModel.message)
        .order_by(PostModel.published_at.desc())
        .limit(lookback)
    )
    return [row[0] for row in res.all() if row[0]]
