"""Unit tests for the Visual Meme & AI Image Sourcing Service."""

from __future__ import annotations

import io
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from app.services.visual_meme import VisualMemeResult, fetch_social_meme, generate_ai_visual_image, obtain_visual_meme


def _jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 300), color=(235, 178, 42)).save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_fetch_social_meme_and_dedupe(test_session, monkeypatch, tmp_path):
    """Verify social meme fetching watermarks image and marks URL as used in AuditLogModel."""
    monkeypatch.setattr("app.services.visual_meme.settings.media_dir", tmp_path)
    monkeypatch.setattr("app.services.image_branding.OUTPUT_MEDIA_DIR", tmp_path)

    img_bytes = _jpeg_bytes()
    meme_api_payload = {
        "memes": [
            {
                "title": "Barca crying after UCL night",
                "url": "https://i.redd.it/testmeme1.jpg",
                "postLink": "https://redd.it/abc123",
                "nsfw": False,
                "spoiler": False,
            }
        ]
    }

    async def mock_get(url, *args, **kwargs):
        resp = MagicMock()
        if "meme-api.com" in url:
            resp.status_code = 200
            resp.json = MagicMock(return_value=meme_api_payload)
        else:
            resp.status_code = 200
            resp.content = img_bytes + b"\x00" * 5000  # exceed 5KB size check cleanly
        return resp

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=mock_get)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.visual_meme.httpx.AsyncClient", lambda *a, **kw: mock_client)

    res1 = await fetch_social_meme(session=test_session, subreddits=["realmadrid"])
    await test_session.commit()

    assert res1 is not None
    assert res1.source == "social_meme"
    assert res1.image_path.exists()

    # Second fetch with same meme URL must skip it (dedupe!)
    res2 = await fetch_social_meme(session=test_session, subreddits=["realmadrid"])
    assert res2 is None


@pytest.mark.asyncio
async def test_generate_ai_visual_image_and_fallback(test_session, monkeypatch, tmp_path):
    """Verify AI image generation watermarks output and falls back to social meme on HTTP error."""
    monkeypatch.setattr("app.services.visual_meme.settings.media_dir", tmp_path)
    monkeypatch.setattr("app.services.image_branding.OUTPUT_MEDIA_DIR", tmp_path)
    monkeypatch.setattr("app.services.visual_meme.craft_ai_visual_prompt", AsyncMock(return_value="royal crown football"))

    img_bytes = _jpeg_bytes()

    captured_urls = []
    async def mock_get_success(url, *args, **kwargs):
        captured_urls.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.content = img_bytes
        return resp

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=mock_get_success)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.visual_meme.httpx.AsyncClient", lambda *a, **kw: mock_client)

    res = await generate_ai_visual_image("El Clasico victory")
    assert res is not None
    assert res.source == "ai_image"
    assert res.image_path.exists()
    assert "model=flux" in captured_urls[0]

    # Now test obtain_visual_meme(mode="ai") fallback when Pollinations fails
    monkeypatch.setattr("app.services.visual_meme.generate_ai_visual_image", AsyncMock(return_value=None))
    fake_social = VisualMemeResult(image_path=res.image_path, source="social_meme", title="Fallback meme")
    monkeypatch.setattr("app.services.visual_meme.fetch_social_meme", AsyncMock(return_value=fake_social))

    fallback_res = await obtain_visual_meme(session=test_session, topic="Madrid", mode="ai")
    assert fallback_res is not None
    assert fallback_res.source == "social_meme"
