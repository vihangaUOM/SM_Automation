"""Add persistent, source-linked generated scripts.

Revision ID: 20261211_0003
Revises: 20261211_0002
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261211_0003"
down_revision: Union[str, None] = "20261211_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "generated_scripts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("topic_id", sa.Uuid(), nullable=False),
        sa.Column("research_report_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("hook", sa.Text(), nullable=False),
        sa.Column("estimated_duration_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "estimated_duration_seconds BETWEEN 45 AND 60",
            name="ck_generated_scripts_duration",
        ),
        sa.ForeignKeyConstraint(["topic_id"], ["topics.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["research_report_id"],
            ["research_reports.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_generated_scripts_topic_id"),
        "generated_scripts",
        ["topic_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_generated_scripts_research_report_id"),
        "generated_scripts",
        ["research_report_id"],
        unique=False,
    )

    op.create_table(
        "generated_script_scenes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("scene_order", sa.Integer(), nullable=False),
        sa.Column("narration", sa.Text(), nullable=False),
        sa.Column("estimated_duration_seconds", sa.Integer(), nullable=False),
        sa.Column("visual_prompt", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "scene_order > 0",
            name="ck_generated_script_scenes_order",
        ),
        sa.CheckConstraint(
            "estimated_duration_seconds > 0",
            name="ck_generated_script_scenes_duration",
        ),
        sa.ForeignKeyConstraint(
            ["script_id"],
            ["generated_scripts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "script_id",
            "scene_order",
            name="uq_generated_script_scenes_order",
        ),
    )
    op.create_index(
        op.f("ix_generated_script_scenes_script_id"),
        "generated_script_scenes",
        ["script_id"],
        unique=False,
    )

    op.create_table(
        "generated_script_hook_claims",
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["claim_id"],
            ["research_claims.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["script_id"],
            ["generated_scripts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("script_id", "claim_id"),
    )

    op.create_table(
        "generated_script_scene_claims",
        sa.Column("scene_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["claim_id"],
            ["research_claims.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["scene_id"],
            ["generated_script_scenes.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("scene_id", "claim_id"),
    )


def downgrade() -> None:
    op.drop_table("generated_script_scene_claims")
    op.drop_table("generated_script_hook_claims")
    op.drop_index(
        op.f("ix_generated_script_scenes_script_id"),
        table_name="generated_script_scenes",
    )
    op.drop_table("generated_script_scenes")
    op.drop_index(
        op.f("ix_generated_scripts_research_report_id"),
        table_name="generated_scripts",
    )
    op.drop_index(
        op.f("ix_generated_scripts_topic_id"),
        table_name="generated_scripts",
    )
    op.drop_table("generated_scripts")
