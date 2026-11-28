"""Initial schema for Madridista AI

Revision ID: 001_initial
Revises: 
Create Date: 2026-11-28 12:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = '001_initial'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('paused', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('killed', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('last_poll', sa.DateTime(timezone=True), nullable=True),
        sa.Column('owner_timezone', sa.String(length=64), nullable=False, server_default='Europe/Madrid'),
        sa.Column('locale', sa.String(length=10), nullable=False, server_default='so'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )

    op.create_table(
        'matches',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('competition_code', sa.String(length=32), nullable=False),
        sa.Column('competition_name', sa.String(length=128), nullable=False),
        sa.Column('home_team', sa.String(length=128), nullable=False),
        sa.Column('away_team', sa.String(length=128), nullable=False),
        sa.Column('home_score', sa.Integer(), nullable=True),
        sa.Column('away_score', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('utc_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('is_manual', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('scorers_known', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('raw_data', sa.Text(), nullable=True),
        sa.Column('last_synced_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_matches_competition_code', 'matches', ['competition_code'])
    op.create_index('ix_matches_status', 'matches', ['status'])
    op.create_index('ix_matches_utc_date', 'matches', ['utc_date'])

    op.create_table(
        'facts_notes',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('note_text', sa.Text(), nullable=False),
        sa.Column('is_consumed', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )

    op.create_table(
        'drafts',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('post_type', sa.String(length=32), nullable=False),
        sa.Column('state', sa.String(length=32), nullable=False, server_default='CREATED'),
        sa.Column('facts_json', sa.Text(), nullable=False, server_default='{}'),
        sa.Column('variants_json', sa.Text(), nullable=False, server_default='{}'),
        sa.Column('chosen_variant', sa.String(length=8), nullable=True),
        sa.Column('chosen_text', sa.Text(), nullable=True),
        sa.Column('media_path', sa.String(length=512), nullable=True),
        sa.Column('risk_flags', sa.Text(), nullable=True),
        sa.Column('warning_notes', sa.Text(), nullable=True),
        sa.Column('telegram_message_id', sa.Integer(), nullable=True),
        sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_drafts_post_type', 'drafts', ['post_type'])
    op.create_index('ix_drafts_state', 'drafts', ['state'])

    op.create_table(
        'posts',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('draft_id', sa.Integer(), nullable=True),
        sa.Column('fb_post_id', sa.String(length=128), nullable=False),
        sa.Column('permalink', sa.String(length=512), nullable=True),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('media_path', sa.String(length=512), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['draft_id'], ['drafts.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_posts_fb_post_id', 'posts', ['fb_post_id'], unique=True)

    op.create_table(
        'comments',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('fb_comment_id', sa.String(length=128), nullable=False),
        sa.Column('post_id', sa.Integer(), nullable=True),
        sa.Column('fb_post_id', sa.String(length=128), nullable=False),
        sa.Column('author_id', sa.String(length=128), nullable=False),
        sa.Column('message', sa.Text(), nullable=False),
        sa.Column('classification', sa.String(length=32), nullable=True),
        sa.Column('is_replied', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['post_id'], ['posts.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_comments_fb_comment_id', 'comments', ['fb_comment_id'], unique=True)
    op.create_index('ix_comments_fb_post_id', 'comments', ['fb_post_id'])

    op.create_table(
        'replies',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('comment_id', sa.Integer(), nullable=False),
        sa.Column('fb_reply_id', sa.String(length=128), nullable=True),
        sa.Column('reply_text', sa.Text(), nullable=False),
        sa.Column('state', sa.String(length=32), nullable=False, server_default='PENDING_APPROVAL'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['comment_id'], ['comments.id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_replies_fb_reply_id', 'replies', ['fb_reply_id'], unique=True)

    op.create_table(
        'api_cache',
        sa.Column('cache_key', sa.String(length=256), nullable=False),
        sa.Column('response_json', sa.Text(), nullable=False),
        sa.Column('status_code', sa.Integer(), nullable=False, server_default='200'),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('cache_key')
    )
    op.create_index('ix_api_cache_expires_at', 'api_cache', ['expires_at'])

    op.create_table(
        'audit_log',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('entity_type', sa.String(length=64), nullable=False),
        sa.Column('entity_id', sa.String(length=64), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('previous_state', sa.String(length=64), nullable=True),
        sa.Column('new_state', sa.String(length=64), nullable=True),
        sa.Column('details', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_audit_log_entity_type', 'audit_log', ['entity_type'])
    op.create_index('ix_audit_log_entity_id', 'audit_log', ['entity_id'])


def downgrade() -> None:
    op.drop_table('audit_log')
    op.drop_table('api_cache')
    op.drop_table('replies')
    op.drop_table('comments')
    op.drop_table('posts')
    op.drop_table('drafts')
    op.drop_table('facts_notes')
    op.drop_table('matches')
    op.drop_table('settings')
