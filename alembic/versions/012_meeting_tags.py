"""Add meeting_tags: tags the user puts on a meeting.

Revision ID: 012_meeting_tags
Revises: 011_action_item_origins
Create Date: 2026-12-20
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "012_meeting_tags"
down_revision = "011_action_item_origins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "meeting_tags",
        sa.Column(
            "meeting_id",
            sa.String,
            sa.ForeignKey("meetings.meeting_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tag", sa.String, primary_key=True),
    )
    op.create_index("idx_meeting_tags_tag", "meeting_tags", ["tag"])


def downgrade() -> None:
    op.drop_index("idx_meeting_tags_tag")
    op.drop_table("meeting_tags")
