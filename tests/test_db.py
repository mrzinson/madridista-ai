"""Tests for database initialization, schema integrity, and models."""

import pytest
from sqlalchemy import select
from app.db.models import (
    AuditLogModel,
    DraftModel,
    MatchModel,
    PostModel,
    SettingsModel,
)


@pytest.mark.asyncio
async def test_database_initial_settings(test_session):
    """Verify default settings row exists and defaults are correct."""
    result = await test_session.execute(select(SettingsModel).where(SettingsModel.id == 1))
    settings_row = result.scalar_one_or_none()
    assert settings_row is not None
    assert settings_row.paused is False
    assert settings_row.killed is False
    assert settings_row.locale == "so"


@pytest.mark.asyncio
async def test_draft_and_post_relationship(test_session):
    """Verify draft creation and post linkage."""
    draft = DraftModel(
        post_type="PRE_MATCH",
        state="PENDING_APPROVAL",
        facts_json='{"match": "Real Madrid vs Barcelona"}',
        variants_json='{"A": "Hala Madrid!", "B": "El Clasico ready!", "C": "Let us go!"}',
        chosen_variant="A",
        chosen_text="Hala Madrid!",
    )
    test_session.add(draft)
    await test_session.commit()
    await test_session.refresh(draft)

    assert draft.id is not None
    assert draft.state == "PENDING_APPROVAL"

    post = PostModel(
        draft_id=draft.id,
        fb_post_id="12345_67890",
        permalink="https://facebook.com/posts/12345_67890",
        message=draft.chosen_text,
    )
    test_session.add(post)
    await test_session.commit()
    await test_session.refresh(post)

    assert post.id is not None
    assert post.draft_id == draft.id


@pytest.mark.asyncio
async def test_audit_log_creation(test_session):
    """Verify audit log records can be recorded."""
    log_entry = AuditLogModel(
        entity_type="draft",
        entity_id="1",
        action="approve",
        previous_state="PENDING_APPROVAL",
        new_state="APPROVED",
        details='{"by": "owner", "variant": "A"}',
    )
    test_session.add(log_entry)
    await test_session.commit()
    await test_session.refresh(log_entry)

    assert log_entry.id is not None
    assert log_entry.action == "approve"
