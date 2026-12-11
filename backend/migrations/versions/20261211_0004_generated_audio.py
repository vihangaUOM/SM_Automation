"""Persist generated Piper narration audio metadata.

Revision ID: 20261211_0004
Revises: 20261211_0003
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261211_0004"
down_revision: Union[str, None] = "20261211_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "generated_audio",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("script_id", sa.Uuid(), nullable=False),
        sa.Column("voice_id", sa.String(length=200), nullable=False),
        sa.Column("model_sha256", sa.String(length=64), nullable=False),
        sa.Column("file_path", sa.String(length=1024), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=False),
        sa.Column("sample_rate", sa.Integer(), nullable=False),
        sa.Column("channels", sa.Integer(), nullable=False),
        sa.Column("sample_width_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("duration_seconds > 0", name="ck_generated_audio_duration"),
        sa.CheckConstraint("sample_rate > 0", name="ck_generated_audio_sample_rate"),
        sa.CheckConstraint("channels = 1", name="ck_generated_audio_channels"),
        sa.CheckConstraint(
            "sample_width_bytes = 2",
            name="ck_generated_audio_sample_width",
        ),
        sa.ForeignKeyConstraint(
            ["script_id"],
            ["generated_scripts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_generated_audio_script_id"),
        "generated_audio",
        ["script_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_generated_audio_script_id"), table_name="generated_audio")
    op.drop_table("generated_audio")
