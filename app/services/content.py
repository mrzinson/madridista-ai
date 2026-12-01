"""Content generation pipeline: template rendering, Gemini generation,
verification, deduplication, single retry, and DraftModel persistence.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from jinja2 import Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.gemini import GeminiClient, GeneratedVariantsResponse
from app.db.models import AuditLogModel, DraftModel
from app.logging_conf import get_logger
from app.services.dedupe import check_similarity, get_recent_post_texts
from app.services.facts import FactsPacket
from app.services.verifier import DraftVerifier

logger = get_logger("madridista.services.content")

TEMPLATE_MAP = {
    "PRE_MATCH": "pre_match.jinja2",
    "FULL_TIME": "full_time.jinja2",
    "NEXT_DAY": "next_day.jinja2",
    "TABLE_SNAPSHOT": "table_snapshot.jinja2",
    "OTHER_MATCH_TAKE": "other_match.jinja2",
    "ENGAGEMENT": "engagement.jinja2",
    "OWNER_IDEA": "owner_idea.jinja2",
    "PHOTO_POST": "photo_post.jinja2",
}


class ContentEngine:
    """Orchestrates draft generation, verification, deduplication, and persistence."""

    def __init__(
        self,
        gemini_client: Optional[GeminiClient] = None,
        verifier: Optional[DraftVerifier] = None,
        templates_dir: Optional[Path] = None,
    ) -> None:
        self.gemini_client = gemini_client or GeminiClient()
        self.verifier = verifier or DraftVerifier(gemini_client=self.gemini_client)
        t_dir = templates_dir or Path("prompts/templates")
        self._jinja = Environment(loader=FileSystemLoader(str(t_dir)), autoescape=False)

    def render_prompt(
        self,
        post_type: str,
        facts: FactsPacket,
        extra_context: Optional[dict[str, Any]] = None,
        feedback: str = "",
    ) -> str:
        template_name = TEMPLATE_MAP.get(post_type, "engagement.jinja2")
        template = self._jinja.get_template(template_name)
        ctx: dict[str, Any] = {
            "facts_json": facts.model_dump_json(indent=2),
            "feedback": feedback,
        }
        if extra_context:
            ctx.update(extra_context)
        return template.render(**ctx)

    async def _verify_and_dedupe_variants(
        self,
        variants: GeneratedVariantsResponse,
        facts_json: str,
        recent_posts: list[str],
        run_llm_verifier: bool = True,
    ) -> tuple[list[str], list[str]]:
        """Check all 3 variants. Returns (blocking_issues, all_risk_flags)."""
        blocking_issues: list[str] = []
        risk_flags: list[str] = []

        for key in ("A", "B", "C"):
            var = getattr(variants, key)
            risk_flags.extend(var.risk_flags)

            v_res = await self.verifier.verify(
                var.post_text, facts_json, run_llm_verifier=run_llm_verifier
            )
            if not v_res.passed:
                for issue in v_res.all_issues:
                    blocking_issues.append(f"[{key}] {issue}")

            d_res = check_similarity(var.post_text, recent_posts)
            if d_res.is_duplicate:
                blocking_issues.append(f"[{key}] {d_res.reason}")

        return blocking_issues, list(dict.fromkeys(risk_flags))

    async def generate_draft(
        self,
        session: AsyncSession,
        post_type: str,
        facts: FactsPacket,
        extra_context: Optional[dict[str, Any]] = None,
        media_path: Optional[str] = None,
        run_llm_verifier: bool = True,
    ) -> DraftModel:
        """Run full generation pipeline and persist a verified DraftModel."""
        facts_json = facts.model_dump_json()
        recent_posts = await get_recent_post_texts(session)

        expires_at = None
        if post_type == "FULL_TIME":
            expires_at = datetime.now(timezone.utc) + timedelta(hours=6)

        # Generate variants with Gemini first (NO DB transaction held open during LLM call)
        ctx_extra = dict(extra_context) if extra_context else {}
        if post_type == "OWNER_IDEA" and "idea_text" not in ctx_extra and facts.owner_notes:
            ctx_extra["idea_text"] = facts.owner_notes[-1]

        prompt = self.render_prompt(post_type, facts, extra_context=ctx_extra or None)
        variants, grounding_sources = await self.gemini_client.generate_variants(prompt)

        issues, risk_flags = await self._verify_and_dedupe_variants(
            variants, facts_json, recent_posts, run_llm_verifier=run_llm_verifier
        )

        # Regenerate once only if strict verification is enabled and issues were found
        if issues and run_llm_verifier:
            logger.info(
                "Verification/dedupe issues on attempt 1, regenerating once",
                issues=issues,
            )
            feedback_str = "\n".join(issues)
            retry_prompt = self.render_prompt(
                post_type, facts, extra_context=ctx_extra or None, feedback=feedback_str
            )
            variants, retry_sources = await self.gemini_client.generate_variants(retry_prompt)
            if retry_sources:
                grounding_sources = retry_sources

            issues, risk_flags = await self._verify_and_dedupe_variants(
                variants, facts_json, recent_posts, run_llm_verifier=run_llm_verifier
            )

        if grounding_sources:
            risk_flags.append("Grounding sources: " + "; ".join(grounding_sources[:3]))

        variants_dict = {
            "A": variants.A.model_dump(),
            "B": variants.B.model_dump(),
            "C": variants.C.model_dump(),
            "_recommendation": {
                "variant": variants.recommended_variant,
                "reason_so": variants.recommendation_reason_so,
            },
        }

        # Now persist in a quick transaction
        draft = DraftModel(
            post_type=post_type,
            state="VERIFIED",
            facts_json=facts_json,
            variants_json=json.dumps(variants_dict),
            risk_flags="\n".join(risk_flags) if risk_flags else None,
            warning_notes="\n".join(issues) if issues else None,
            media_path=media_path,
            expires_at=expires_at,
        )
        session.add(draft)
        await session.flush()

        session.add(
            AuditLogModel(
                entity_type="draft",
                entity_id=str(draft.id),
                action="generated_and_verified",
                previous_state="CREATED",
                new_state="VERIFIED",
                details=json.dumps({"warnings": len(issues), "post_type": post_type}),
            )
        )
        await session.commit()
        await session.refresh(draft)

        logger.info(
            "Draft generated and verified",
            draft_id=draft.id,
            post_type=post_type,
            warnings=len(issues),
        )
        return draft
