"""Tests for GeminiClient: structured output, temperature, daily cap, grounding."""

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.clients.gemini import (
    DailyQuotaTracker,
    DraftVariant,
    GeminiClient,
    GeminiQuotaExceededError,
    GeneratedVariantsResponse,
    VerifierResponse,
)


def _mock_genai_client(parsed_obj):
    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.parsed = parsed_obj
    mock_resp.candidates = []
    mock_client.aio.models.generate_content = AsyncMock(return_value=mock_resp)
    return mock_client


@pytest.mark.asyncio
async def test_gemini_generate_variants_structured():
    """Verify generate_variants uses temp=0.9 and returns parsed A/B/C variants."""
    expected = GeneratedVariantsResponse(
        A=DraftVariant(post_text="Variant A text", facts_used=["Real Madrid vs Getafe"]),
        B=DraftVariant(post_text="Variant B text", facts_used=["La Liga"]),
        C=DraftVariant(post_text="Variant C text", facts_used=[]),
    )
    mock_sdk = _mock_genai_client(expected)
    client = GeminiClient(api_key="test", client=mock_sdk, enable_grounding=False)

    variants, sources = await client.generate_variants("Write something funny")
    assert variants.A.post_text == "Variant A text"
    assert variants.B.post_text == "Variant B text"
    assert sources == []

    call_kwargs = mock_sdk.aio.models.generate_content.call_args.kwargs
    assert call_kwargs["config"].temperature == 0.9
    assert call_kwargs["config"].tools is None


@pytest.mark.asyncio
async def test_gemini_verifier_temperature_zero():
    """Verify verify_claims runs at temperature=0.0."""
    expected = VerifierResponse(supported=True, unsupported_claims=[], safety_issues=[])
    mock_sdk = _mock_genai_client(expected)
    client = GeminiClient(api_key="test", client=mock_sdk)

    res = await client.verify_claims("Real Madrid won 2-0!", '{"score": "2-0"}')
    assert res.supported is True
    call_kwargs = mock_sdk.aio.models.generate_content.call_args.kwargs
    assert call_kwargs["config"].temperature == 0.0


@pytest.mark.asyncio
async def test_gemini_daily_quota_cap():
    """Verify DailyQuotaTracker blocks calls once max_calls_per_day is reached."""
    tracker = DailyQuotaTracker(max_calls_per_day=2)
    expected = VerifierResponse(supported=True)
    mock_sdk = _mock_genai_client(expected)
    client = GeminiClient(api_key="test", client=mock_sdk, quota_tracker=tracker)

    await client.verify_claims("Post 1", "{}")
    await client.verify_claims("Post 2", "{}")
    assert tracker.calls_today == 2

    with pytest.raises(GeminiQuotaExceededError):
        await client.verify_claims("Post 3", "{}")
