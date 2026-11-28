"""Facts Packet builder and football-data match synchronization service.

This module is the single source of truth for all football facts passed to the LLM.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.footballdata import FootballDataClient, FootballDataError
from app.config import settings
from app.db.models import FactsNoteModel, MatchModel
from app.logging_conf import get_logger

logger = get_logger("madridista.services.facts")


class ScorerFact(BaseModel):
    player_name: str
    team_name: str
    minute: Optional[int] = None


class MatchFact(BaseModel):
    match_id: int
    competition_code: str
    competition_name: str
    home_team: str
    away_team: str
    utc_date: str
    status: str
    home_score: Optional[int] = None
    away_score: Optional[int] = None
    half_time_home: Optional[int] = None
    half_time_away: Optional[int] = None
    scorers: list[ScorerFact] = Field(default_factory=list)
    lineups: Optional[dict[str, list[str]]] = None


class StandingRowFact(BaseModel):
    position: int
    team_name: str
    played: int
    won: int
    draw: int
    lost: int
    points: int
    goal_difference: int


class FactsPacket(BaseModel):
    """Structured ground-truth facts passed as FACTS_PACKET to the content engine."""

    generated_at: str
    team_name: str = "Real Madrid"
    fd_plan: str = "free"
    scorers_known: bool = False
    match: Optional[MatchFact] = None
    matches: list[MatchFact] = Field(default_factory=list)
    standings: list[StandingRowFact] = Field(default_factory=list)
    standings_competition: Optional[str] = None
    last_5_form: list[str] = Field(default_factory=list)
    owner_notes: list[str] = Field(default_factory=list)


def _parse_api_match(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a football-data.org match JSON dict for DB upsert."""
    comp = raw.get("competition", {})
    home = raw.get("homeTeam", {})
    away = raw.get("awayTeam", {})
    score = raw.get("score", {})
    full_time = score.get("fullTime", {})

    utc_str = raw.get("utcDate", "")
    try:
        utc_dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
    except ValueError:
        utc_dt = datetime.now(timezone.utc)

    return {
        "id": int(raw["id"]),
        "competition_code": comp.get("code", "UNK"),
        "competition_name": comp.get("name", "Unknown Competition"),
        "home_team": home.get("shortName") or home.get("name") or "Home",
        "away_team": away.get("shortName") or away.get("name") or "Away",
        "home_score": full_time.get("home"),
        "away_score": full_time.get("away"),
        "status": raw.get("status", "SCHEDULED"),
        "utc_date": utc_dt,
        "raw_data": json.dumps(raw),
    }


def _match_model_to_fact(m: MatchModel, fd_plan: str) -> MatchFact:
    """Convert a MatchModel DB row into a MatchFact, respecting FD_PLAN."""
    half_home: Optional[int] = None
    half_away: Optional[int] = None
    scorers: list[ScorerFact] = []
    lineups: Optional[dict[str, list[str]]] = None

    if m.raw_data and not m.is_manual:
        try:
            raw = json.loads(m.raw_data)
            ht = raw.get("score", {}).get("halfTime", {})
            half_home = ht.get("home")
            half_away = ht.get("away")

            if fd_plan in ("livescores", "deep"):
                for g in raw.get("goals", []):
                    scorer_name = g.get("scorer", {}).get("name")
                    team_name = g.get("team", {}).get("name", "")
                    if scorer_name:
                        scorers.append(
                            ScorerFact(
                                player_name=scorer_name,
                                team_name=team_name,
                                minute=g.get("minute"),
                            )
                        )

            if fd_plan == "deep":
                home_lineup = [p.get("name", "") for p in raw.get("homeTeam", {}).get("lineup", [])]
                away_lineup = [p.get("name", "") for p in raw.get("awayTeam", {}).get("lineup", [])]
                if home_lineup or away_lineup:
                    lineups = {"home": home_lineup, "away": away_lineup}
        except (json.JSONDecodeError, TypeError):
            pass

    return MatchFact(
        match_id=m.id,
        competition_code=m.competition_code,
        competition_name=m.competition_name,
        home_team=m.home_team,
        away_team=m.away_team,
        utc_date=m.utc_date.isoformat() if m.utc_date else "",
        status=m.status,
        home_score=m.home_score,
        away_score=m.away_score,
        half_time_home=half_home,
        half_time_away=half_away,
        scorers=scorers,
        lineups=lineups,
    )


class FactsService:
    """Service for syncing match fixtures and assembling FactsPacket objects."""

    def __init__(self, fd_plan: Optional[str] = None) -> None:
        self.fd_plan = fd_plan or settings.fd_plan

    async def sync_team_matches(
        self,
        session: AsyncSession,
        fd_client: FootballDataClient,
        team_id: Optional[int] = None,
    ) -> int:
        """Fetch and upsert team matches from football-data.org into SQLite."""
        tid = team_id or settings.team.id
        data = await fd_client.team_matches(tid, limit=20)
        matches_raw = data.get("matches", [])
        count = 0
        now = datetime.now(timezone.utc)

        for raw in matches_raw:
            parsed = _parse_api_match(raw)
            existing_res = await session.execute(
                select(MatchModel).where(MatchModel.id == parsed["id"])
            )
            row = existing_res.scalar_one_or_none()
            if row is None:
                row = MatchModel(
                    **parsed,
                    is_manual=False,
                    scorers_known=self.fd_plan in ("livescores", "deep")
                    and bool(raw.get("goals")),
                    last_synced_at=now,
                )
                session.add(row)
            else:
                if not row.is_manual:
                    for k, v in parsed.items():
                        setattr(row, k, v)
                    row.last_synced_at = now
                    if self.fd_plan in ("livescores", "deep") and raw.get("goals"):
                        row.scorers_known = True
            count += 1

        await session.commit()
        logger.info("Synced team matches to DB", team_id=tid, count=count)
        return count

    async def compute_last_5_form(
        self, session: AsyncSession, team_name: Optional[str] = None
    ) -> list[str]:
        """Compute last 5 finished match results (W/D/L) for the target team."""
        target = (team_name or settings.team.short_name).lower()
        res = await session.execute(
            select(MatchModel)
            .where(MatchModel.status == "FINISHED")
            .order_by(MatchModel.utc_date.desc())
            .limit(20)
        )
        rows = res.scalars().all()

        form: list[str] = []
        for m in rows:
            if m.home_score is None or m.away_score is None:
                continue
            home_l = m.home_team.lower()
            away_l = m.away_team.lower()
            if target in home_l:
                if m.home_score > m.away_score:
                    form.append("W")
                elif m.home_score < m.away_score:
                    form.append("L")
                else:
                    form.append("D")
            elif target in away_l:
                if m.away_score > m.home_score:
                    form.append("W")
                elif m.away_score < m.home_score:
                    form.append("L")
                else:
                    form.append("D")
            if len(form) >= 5:
                break

        return form

    async def fetch_standings_snapshot(
        self,
        fd_client: FootballDataClient,
        competition_code: str = "PD",
        top_n: int = 6,
    ) -> list[StandingRowFact]:
        """Fetch top N teams plus Real Madrid from standings."""
        try:
            data = await fd_client.standings(competition_code)
        except FootballDataError as exc:
            logger.warning("Failed to fetch standings", competition=competition_code, error=str(exc))
            return []

        standings_list = data.get("standings", [])
        total_table = next(
            (s.get("table", []) for s in standings_list if s.get("type") == "TOTAL"),
            standings_list[0].get("table", []) if standings_list else [],
        )

        rows: list[StandingRowFact] = []
        team_short = settings.team.short_name.lower()
        seen_positions: set[int] = set()

        for entry in total_table:
            pos = int(entry.get("position", 0))
            t_info = entry.get("team", {})
            t_name = t_info.get("shortName") or t_info.get("name") or "Unknown"
            is_target = team_short in t_name.lower() or t_info.get("id") == settings.team.id

            if pos <= top_n or is_target:
                if pos not in seen_positions:
                    seen_positions.add(pos)
                    rows.append(
                        StandingRowFact(
                            position=pos,
                            team_name=t_name,
                            played=int(entry.get("playedGames", 0)),
                            won=int(entry.get("won", 0)),
                            draw=int(entry.get("draw", 0)),
                            lost=int(entry.get("lost", 0)),
                            points=int(entry.get("points", 0)),
                            goal_difference=int(entry.get("goalDifference", 0)),
                        )
                    )

        rows.sort(key=lambda r: r.position)
        return rows

    async def build_facts_packet(
        self,
        session: AsyncSession,
        fd_client: Optional[FootballDataClient] = None,
        match_id: Optional[int] = None,
        competition_code: str = "PD",
        include_standings: bool = True,
        include_form: bool = True,
        consume_notes: bool = False,
    ) -> FactsPacket:
        """Assemble a complete FactsPacket from DB and optional FootballDataClient."""
        target_match: Optional[MatchFact] = None
        all_matches: list[MatchFact] = []
        scorers_known = False

        if match_id is not None:
            res = await session.execute(select(MatchModel).where(MatchModel.id == match_id))
            m_row = res.scalar_one_or_none()
            if m_row is not None:
                target_match = _match_model_to_fact(m_row, self.fd_plan)
                all_matches.append(target_match)
                scorers_known = bool(target_match.scorers) or (
                    m_row.is_manual and m_row.scorers_known
                )
        else:
            # Grab recent/upcoming matches from DB
            res = await session.execute(
                select(MatchModel).order_by(MatchModel.utc_date.desc()).limit(5)
            )
            for m_row in res.scalars().all():
                mf = _match_model_to_fact(m_row, self.fd_plan)
                all_matches.append(mf)
            if all_matches:
                target_match = all_matches[0]
                scorers_known = bool(target_match.scorers)

        # Owner notes from /facts
        notes_res = await session.execute(
            select(FactsNoteModel)
            .where(FactsNoteModel.is_consumed == False)  # noqa: E712
            .order_by(FactsNoteModel.created_at.asc())
        )
        note_rows = notes_res.scalars().all()
        owner_notes = [n.note_text for n in note_rows]
        if consume_notes and note_rows:
            for n in note_rows:
                n.is_consumed = True
            await session.commit()

        form = await self.compute_last_5_form(session) if include_form else []

        standings_rows: list[StandingRowFact] = []
        if include_standings and fd_client is not None:
            standings_rows = await self.fetch_standings_snapshot(
                fd_client, competition_code=competition_code
            )

        return FactsPacket(
            generated_at=datetime.now(timezone.utc).isoformat(),
            team_name=settings.team.short_name,
            fd_plan=self.fd_plan,
            scorers_known=scorers_known,
            match=target_match,
            matches=all_matches,
            standings=standings_rows,
            standings_competition=competition_code if standings_rows else None,
            last_5_form=form,
            owner_notes=owner_notes,
        )
