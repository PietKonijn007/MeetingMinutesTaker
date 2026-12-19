"""Add action_item_origins: action items as first extracted.

Revision ID: 011_action_item_origins
Revises: 010_pipeline_jobs
Create Date: 2026-12-19
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "011_action_item_origins"
down_revision = "010_pipeline_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "action_item_origins",
        sa.Column("action_item_id", sa.String, primary_key=True),
        sa.Column("meeting_id", sa.String, nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("owner", sa.String, nullable=True),
        sa.Column("due_date", sa.String, nullable=True),
    )
    op.create_index("idx_action_item_origins_meeting", "action_item_origins", ["meeting_id"])


def downgrade() -> None:
    op.drop_index("idx_action_item_origins_meeting")
    op.drop_table("action_item_origins")
