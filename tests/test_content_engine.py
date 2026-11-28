"""Tests for ContentEngine pipeline, single retry, warning flags, and 20-draft audit."""

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.clients.gemini import (
    DraftVariant,
    GeneratedVariantsResponse,
    VerifierResponse,
)
from app.services.content import ContentEngine
from app.services.facts import FactsPacket, MatchFact, StandingRowFact


def _sample_facts() -> FactsPacket:
    return FactsPacket(
        generated_at=datetime.now(timezone.utc).isoformat(),
        team_name="Real Madrid",
        fd_plan="free",
        scorers_known=False,
        match=MatchFact(
            match_id=901,
            competition_code="PD",
            competition_name="La Liga",
            home_team="Real Madrid",
            away_team="Valencia",
            utc_date="2026-11-28T20:00:00Z",
            status="FINISHED",
            home_score=2,
            away_score=0,
        ),
        standings=[
            StandingRowFact(
                position=1,
                team_name="Real Madrid",
                played=14,
                won=11,
                draw=2,
                lost=1,
                points=35,
                goal_difference=22,
            )
        ],
        last_5_form=["W", "W", "D", "W", "W"],
        owner_notes=[],
    )


@pytest.mark.asyncio
async def test_content_engine_regenerates_once_and_flags_persistent_issues(test_session):
    """If attempt 1 has unsupported facts, regenerate once; if still failing, attach warning_notes."""
    bad_variants = GeneratedVariantsResponse(
        A=DraftVariant(post_text="Valencia beaten 2-0! Rodrygo scored in the 88th minute! 🤍"),
        B=DraftVariant(post_text="Clean 2-0 win over Valencia in La Liga. Top of the table! 🤍"),
        C=DraftVariant(post_text="35 points on the board after beating Valencia 2-0. 👑"),
    )
    good_variants = GeneratedVariantsResponse(
        A=DraftVariant(post_text="Full time. 2-0 against Valencia. 35 points and counting! 🤍 #HalaMadrid"),
        B=DraftVariant(post_text="Clean sheet, 2-0 over Valencia, 1st in La Liga. Good night! 👑"),
        C=DraftVariant(post_text="Another 2-0 win in La Liga! How are we feeling, Madridistas? 🔥"),
    )

    mock_gemini = MagicMock()
    # First call returns bad_variants (ungrounded 'Rodrygo' & '88'), second returns good_variants
    mock_gemini.generate_variants = AsyncMock(
        side_effect=[(bad_variants, []), (good_variants, [])]
    )
    mock_gemini.verify_claims = AsyncMock(
        return_value=VerifierResponse(supported=True, unsupported_claims=[], safety_issues=[])
    )

    engine = ContentEngine(gemini_client=mock_gemini)
    draft = await engine.generate_draft(
        test_session, post_type="FULL_TIME", facts=_sample_facts()
    )

    assert mock_gemini.generate_variants.await_count == 2
    assert draft.state == "VERIFIED"
    assert draft.warning_notes is None  # Retry fixed it!
    assert draft.expires_at is not None  # FULL_TIME expires in 6h

    # Now test persistent failure -> warning_notes must be populated
    mock_gemini_fail = MagicMock()
    mock_gemini_fail.generate_variants = AsyncMock(
        side_effect=[(bad_variants, []), (bad_variants, [])]
    )
    mock_gemini_fail.verify_claims = AsyncMock(
        return_value=VerifierResponse(supported=True)
    )
    engine_fail = ContentEngine(gemini_client=mock_gemini_fail)
    draft_warned = await engine_fail.generate_draft(
        test_session, post_type="FULL_TIME", facts=_sample_facts()
    )
    assert draft_warned.warning_notes is not None
    assert "Rodrygo" in draft_warned.warning_notes or "88" in draft_warned.warning_notes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "idx,post_type,text_a",
    [
        (1, "PRE_MATCH", "Pre-match mood against Valencia in La Liga: calm. Ready? 🤍 #HalaMadrid"),
        (2, "PRE_MATCH", "Kickoff approaches against Valencia. 35 points so far, let's keep pushing!"),
        (3, "FULL_TIME", "Full time against Valencia: 2-0! Clean sheet and three points. 🤍"),
        (4, "FULL_TIME", "2-0 over Valencia in La Liga! Top spot with 35 points. 👑"),
        (5, "NEXT_DAY", "Morning after a 2-0 win over Valencia hits different. Coffee tastes sweeter! ☕"),
        (6, "NEXT_DAY", "Still smiling about that 2-0 victory over Valencia in La Liga. 🤍"),
        (7, "TABLE_SNAPSHOT", "Position 1 in La Liga with 35 points after 14 games. Cozy at the top! 👑"),
        (8, "TABLE_SNAPSHOT", "22 goal difference and 35 points in La Liga. Not bad at all. 🔥"),
        (9, "OTHER_MATCH_TAKE", "Interesting weekend in the league while Real Madrid sit on 35 points."),
        (10, "OTHER_MATCH_TAKE", "Football chaos everywhere today, meanwhile Real Madrid stay focused."),
        (11, "ENGAGEMENT", "Madridistas, what was your favourite moment from the 2-0 win over Valencia?"),
        (12, "ENGAGEMENT", "Honest rating out of 10 for the Valencia performance? Drop yours below! 🤍"),
        (13, "OWNER_IDEA", "Just thinking about how solid Real Madrid looked in that 2-0 win."),
        (14, "PHOTO_POST", "Matchday vibes from the heart of Madrid! Ready for Valencia? 🤍"),
        (15, "PRE_MATCH", "La Liga returns! Real Madrid vs Valencia is almost here. Predictions?"),
        (16, "FULL_TIME", "Job done against Valencia. 2-0 and on to the next one! #HalaMadrid"),
        (17, "NEXT_DAY", "Waking up with 35 points in La Liga feels pretty good, not gonna lie."),
        (18, "TABLE_SNAPSHOT", "11 wins, 2 draws, 1 loss. That La Liga form looks dangerous. 👑"),
        (19, "ENGAGEMENT", "Who stood out most to you in our 2-0 win over Valencia?"),
        (20, "OWNER_IDEA", "Four wins in our last five matches! Keep the momentum rolling, Madridistas! 🔥"),
    ],
)
async def test_20_sample_drafts_zero_unsupported_facts(test_session, idx, post_type, text_a):
    """Audit 20 sample drafts across all post types: verify clean drafts pass with 0 warnings."""
    variants = GeneratedVariantsResponse(
        A=DraftVariant(post_text=text_a),
        B=DraftVariant(
            post_text=(
                "Real Madrid beat Valencia 2-0 in La Liga! "
                "Three more points and still top of the table with 35 points. 🤍"
            )
        ),
        C=DraftVariant(
            post_text=(
                "Another three points in La Liga for Real Madrid! "
                "Valencia could not stop us tonight — 2-0 and looking strong! 👑"
            )
        ),
    )
    mock_gemini = MagicMock()
    mock_gemini.generate_variants = AsyncMock(return_value=(variants, []))
    mock_gemini.verify_claims = AsyncMock(return_value=VerifierResponse(supported=True))

    engine = ContentEngine(gemini_client=mock_gemini)
    draft = await engine.generate_draft(
        test_session,
        post_type=post_type,
        facts=_sample_facts(),
        extra_context={"idea_text": "Solid 2-0 win", "photo_instruction": "Matchday"},
    )
    assert draft.state == "VERIFIED"
    assert draft.warning_notes is None
