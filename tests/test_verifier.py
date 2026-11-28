"""Tests for DraftVerifier deterministic and LLM verification."""

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.clients.gemini import VerifierResponse
from app.services.verifier import DraftVerifier, run_deterministic_checks


SAMPLE_FACTS_JSON = (
    '{"match": {"home_team": "Real Madrid", "away_team": "Sevilla", '
    '"home_score": 2, "away_score": 0, "competition_name": "La Liga"}}'
)


def test_deterministic_checks_pass_clean_post():
    post = "Full time. 2-0 against Sevilla in La Liga. Heart rate: calm. 🤍 #HalaMadrid"
    issues = run_deterministic_checks(post, SAMPLE_FACTS_JSON)
    assert issues == []


def test_deterministic_checks_emoji_and_hashtag_caps():
    post = "What a win over Sevilla! 🤍👑🔥⚽ #HalaMadrid #RealMadrid #LaLiga"
    issues = run_deterministic_checks(post, SAMPLE_FACTS_JSON)
    assert any("Too many emojis" in i for i in issues)
    assert any("Too many hashtags" in i for i in issues)


def test_deterministic_checks_banned_phrases():
    post = "Like to win a jersey! Bet now with promo code MADRID10 for Sevilla."
    issues = run_deterministic_checks(post, SAMPLE_FACTS_JSON)
    assert any("like to win" in i.lower() for i in issues)
    assert any("bet now" in i.lower() for i in issues)


def test_deterministic_checks_ungrounded_numbers_and_names():
    post = "Sevilla had 24 shots and Mbappe scored in the 87th minute!"
    issues = run_deterministic_checks(post, SAMPLE_FACTS_JSON)
    assert any("24" in i for i in issues)
    assert any("87" in i for i in issues)
    assert any("Mbappe" in i for i in issues)


def test_deterministic_checks_non_english():
    post = "Guul weyn ayay gaartay Real Madrid caawa, Sevilla waxay ku guuldaraysatay."
    issues = run_deterministic_checks(post, SAMPLE_FACTS_JSON)
    assert any("Non-English" in i for i in issues)


@pytest.mark.asyncio
async def test_verifier_combines_llm_and_deterministic():
    mock_gemini = MagicMock()
    mock_gemini.verify_claims = AsyncMock(
        return_value=VerifierResponse(
            supported=False,
            unsupported_claims=["Claimed Courtois made 9 saves"],
            safety_issues=[],
        )
    )
    verifier = DraftVerifier(gemini_client=mock_gemini)
    res = await verifier.verify("What a win against Sevilla!", SAMPLE_FACTS_JSON)
    assert res.passed is False
    assert "Claimed Courtois made 9 saves" in res.unsupported_claims
