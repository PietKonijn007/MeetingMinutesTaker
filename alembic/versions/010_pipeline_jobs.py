"""Add pipeline_jobs: durable queue and lease for meeting pipelines.

Revision ID: 010_pipeline_jobs
Revises: 009_annotations
Create Date: 2026-12-19
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "010_pipeline_jobs"
down_revision = "009_annotations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_jobs",
        sa.Column("meeting_id", sa.String, primary_key=True),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("from_stage", sa.String, nullable=True),
        sa.Column("owner", sa.String, nullable=True),
        sa.Column("heartbeat_at", sa.DateTime, nullable=True),
        sa.Column("progress_at", sa.DateTime, nullable=True),
        sa.Column("progress_note", sa.String, nullable=True),
        sa.Column("stall_after_seconds", sa.Integer, nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("attempt_stage", sa.String, nullable=True),
        sa.Column("next_attempt_at", sa.DateTime, nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("queued_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.CheckConstraint(
            "status IN ('queued','running','retry_wait','succeeded','failed')",
            name="ck_pipeline_jobs_status",
        ),
    )
    op.create_index("idx_pipeline_jobs_status", "pipeline_jobs", ["status"])


def downgrade() -> None:
    op.drop_index("idx_pipeline_jobs_status")
    op.drop_table("pipeline_jobs")
