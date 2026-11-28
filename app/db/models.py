"""Database models for Madridista AI.

Includes: settings, matches, facts_notes, drafts, posts, comments, replies,
api_cache, and audit_log.
"""

from datetime import datetime
from typing import Optional
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, utc_now


class SettingsModel(Base):
    """Singleton-style settings table persisting kill switch, pause state, etc."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    killed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_poll: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_timezone: Mapped[str] = mapped_column(String(64), default="Europe/Madrid")
    locale: Mapped[str] = mapped_column(String(10), default="so")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class MatchModel(Base):
    """Match fixture and results cache/store."""

    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # FD match id or manual id
    competition_code: Mapped[str] = mapped_column(String(32), index=True)
    competition_name: Mapped[str] = mapped_column(String(128))
    home_team: Mapped[str] = mapped_column(String(128))
    away_team: Mapped[str] = mapped_column(String(128))
    home_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    away_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), index=True)  # SCHEDULED, TIMED, IN_PLAY, PAUSED, FINISHED
    utc_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    scorers_known: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_data: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class FactsNoteModel(Base):
    """Manual fact notes sent by the owner via /facts command."""

    __tablename__ = "facts_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    note_text: Mapped[str] = mapped_column(Text, nullable=False)
    is_consumed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DraftModel(Base):
    """Content draft pipeline from creation to approval and publication."""

    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_type: Mapped[str] = mapped_column(String(32), index=True)  # PRE_MATCH, FULL_TIME, etc.
    state: Mapped[str] = mapped_column(
        String(32), default="CREATED", index=True
    )  # CREATED, GENERATED, VERIFIED, PENDING_APPROVAL, APPROVED, SCHEDULED, PUBLISHED, REJECTED, EXPIRED, FAILED
    facts_json: Mapped[str] = mapped_column(Text, default="{}")
    variants_json: Mapped[str] = mapped_column(Text, default="{}")
    chosen_variant: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)  # 'A', 'B', 'C'
    chosen_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    media_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    risk_flags: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    warning_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    telegram_message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    post: Mapped[Optional["PostModel"]] = relationship(
        "PostModel", back_populates="draft", uselist=False
    )


class PostModel(Base):
    """Published Facebook posts archive."""

    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("drafts.id"), nullable=True
    )
    fb_post_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    permalink: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    media_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    draft: Mapped[Optional[DraftModel]] = relationship("DraftModel", back_populates="post")
    comments: Mapped[list["CommentModel"]] = relationship(
        "CommentModel", back_populates="post", cascade="all, delete-orphan"
    )


class CommentModel(Base):
    """Facebook comments fetched for reply drafting."""

    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fb_comment_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    post_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("posts.id"), nullable=True
    )
    fb_post_id: Mapped[str] = mapped_column(String(128), index=True)
    author_id: Mapped[str] = mapped_column(String(128))
    message: Mapped[str] = mapped_column(Text)
    classification: Mapped[Optional[str]] = mapped_column(
        String(32), nullable=True
    )  # praise, question, banter, spam, abuse, other
    is_replied: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    post: Mapped[Optional[PostModel]] = relationship("PostModel", back_populates="comments")
    replies: Mapped[list["ReplyModel"]] = relationship(
        "ReplyModel", back_populates="comment", cascade="all, delete-orphan"
    )


class ReplyModel(Base):
    """Replies drafted and published to Facebook comments."""

    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    comment_id: Mapped[int] = mapped_column(Integer, ForeignKey("comments.id"), nullable=False)
    fb_reply_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, nullable=True)
    reply_text: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(
        String(32), default="PENDING_APPROVAL"
    )  # PENDING_APPROVAL, APPROVED, PUBLISHED, SKIPPED, REJECTED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    comment: Mapped[CommentModel] = relationship("CommentModel", back_populates="replies")


class ApiCacheModel(Base):
    """TTL cache for external API calls (e.g. football-data)."""

    __tablename__ = "api_cache"

    cache_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditLogModel(Base):
    """Audit trail for state changes, approvals, publish events, and errors."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(64), index=True)
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(64))
    previous_state: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    new_state: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
