"""Tests for FactsService, FactsPacket assembly, manual match entry, and /today."""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select

from app.clients.footballdata import FootballDataClient, TokenBucketRateLimiter
from app.db.models import FactsNoteModel, MatchModel
from app.services.facts import FactsService
from app.telegram_bot.handlers.commands import cmd_today
from app.telegram_bot.handlers.match_entry import (
    _save_manual_match,
)


@pytest.mark.asyncio
async def test_sync_and_build_facts_packet_free_vs_deep(test_session):
    """Verify FactsPacket assembly, last-5 form, standings, owner_notes, and FD_PLAN."""
    now = datetime.now(timezone.utc)
    sample_match_raw = {
        "id": 5001,
        "utcDate": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "FINISHED",
        "competition": {"code": "PD", "name": "La Liga"},
        "homeTeam": {
            "id": 86,
            "name": "Real Madrid CF",
            "shortName": "Real Madrid",
            "lineup": [{"name": "Courtois"}, {"name": "Valverde"}],
        },
        "awayTeam": {
            "id": 81,
            "name": "FC Barcelona",
            "shortName": "Barcelona",
            "lineup": [{"name": "Ter Stegen"}],
        },
        "score": {
            "fullTime": {"home": 3, "away": 1},
            "halfTime": {"home": 1, "away": 0},
        },
        "goals": [
            {"minute": 14, "scorer": {"name": "Vinicius Jr"}, "team": {"name": "Real Madrid"}},
            {"minute": 70, "scorer": {"name": "Bellingham"}, "team": {"name": "Real Madrid"}},
        ],
    }

    standings_raw = {
        "standings": [
            {
                "type": "TOTAL",
                "table": [
                    {
                        "position": 1,
                        "team": {"id": 86, "shortName": "Real Madrid"},
                        "playedGames": 14,
                        "won": 11,
                        "draw": 2,
                        "lost": 1,
                        "points": 35,
                        "goalDifference": 22,
                    },
                    {
                        "position": 2,
                        "team": {"id": 81, "shortName": "Barcelona"},
                        "playedGames": 14,
                        "won": 10,
                        "draw": 2,
                        "lost": 2,
                        "points": 32,
                        "goalDifference": 18,
                    },
                ],
            }
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "/teams/86/matches" in request.url.path:
            return httpx.Response(200, json={"matches": [sample_match_raw]})
        if "/competitions/PD/standings" in request.url.path:
            return httpx.Response(200, json=standings_raw)
        return httpx.Response(404)

    @asynccontextmanager
    async def mock_session_factory():
        yield test_session

    fd_client = FootballDataClient(
        api_key="test",
        transport=httpx.MockTransport(handler),
        limiter=TokenBucketRateLimiter(rate_per_minute=60),
        use_cache=False,
        session_factory=mock_session_factory,
    )

    # Add an owner note via /facts
    test_session.add(FactsNoteModel(note_text="Bernabeu roof is closed", is_consumed=False))
    await test_session.commit()

    # 1. Free tier: scorers_known must be False, no lineups/scorers exposed
    free_svc = FactsService(fd_plan="free")
    synced = await free_svc.sync_team_matches(test_session, fd_client, team_id=86)
    assert synced == 1

    free_pkt = await free_svc.build_facts_packet(
        test_session, fd_client=fd_client, match_id=5001, consume_notes=False
    )
    assert free_pkt.scorers_known is False
    assert free_pkt.match is not None
    assert free_pkt.match.home_score == 3
    assert free_pkt.match.half_time_home == 1
    assert free_pkt.match.scorers == []
    assert free_pkt.match.lineups is None
    assert free_pkt.last_5_form == ["W"]
    assert len(free_pkt.standings) == 2
    assert "Bernabeu roof is closed" in free_pkt.owner_notes

    # 2. Deep tier: scorers and lineups exposed, scorers_known=True
    deep_svc = FactsService(fd_plan="deep")
    deep_pkt = await deep_svc.build_facts_packet(
        test_session, fd_client=fd_client, match_id=5001, consume_notes=True
    )
    assert deep_pkt.scorers_known is True
    assert deep_pkt.match is not None
    assert len(deep_pkt.match.scorers) == 2
    assert deep_pkt.match.scorers[0].player_name == "Vinicius Jr"
    assert deep_pkt.match.lineups is not None
    assert "Courtois" in deep_pkt.match.lineups["home"]


@pytest.mark.asyncio
async def test_manual_match_entry_and_today_command(test_session, monkeypatch):
    """Verify manual /match entry persists and /today displays it."""
    @asynccontextmanager
    async def mock_get_session():
        yield test_session

    monkeypatch.setattr("app.telegram_bot.handlers.match_entry.get_session", mock_get_session)
    monkeypatch.setattr("app.telegram_bot.handlers.commands.get_session", mock_get_session)

    update = MagicMock()
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()
    ctx = MagicMock()
    ctx.user_data = {
        "locale": "en",
        "manual_match": {
            "competition": "Copa del Rey",
            "home": "Real Madrid",
            "away": "Atletico Madrid",
            "score": "2-1",
        },
    }

    await _save_manual_match(update, ctx, notes="Extra time winner")

    res = await test_session.execute(select(MatchModel).where(MatchModel.is_manual == True))  # noqa: E712
    manual_match = res.scalar_one_or_none()
    assert manual_match is not None
    assert manual_match.competition_name == "Copa del Rey"
    assert manual_match.home_score == 2
    assert manual_match.away_score == 1
    assert manual_match.scorers_known is True

    # Run /today
    today_update = MagicMock()
    today_update.message = MagicMock()
    today_update.message.reply_text = AsyncMock()
    await cmd_today(today_update, ctx)
    sent_text = today_update.message.reply_text.call_args[0][0]
    assert "Real Madrid" in sent_text
    assert "Atletico Madrid" in sent_text
    assert "Copa del Rey" in sent_text
