"""Add topic deduplication and research records.

Revision ID: 20261211_0002
Revises: 20261210_0001
Create Date: 2026-12-11
"""

import re
import unicodedata
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261211_0002"
down_revision: Union[str, None] = "20261210_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _normalize_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title)
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def upgrade() -> None:
    op.add_column(
        "topics",
        sa.Column("normalized_title", sa.String(length=600), nullable=True),
    )
    connection = op.get_bind()
    topics = sa.table(
        "topics",
        sa.column("id", sa.Uuid()),
        sa.column("title", sa.String(length=200)),
        sa.column("normalized_title", sa.String(length=600)),
    )
    existing_topics = connection.execute(
        sa.select(topics.c.id, topics.c.title)
    ).all()
    normalized_titles: dict[str, str] = {}
    for topic_id, title in existing_topics:
        normalized_title = _normalize_title(title)
        if normalized_title in normalized_titles:
            raise RuntimeError(
                "Existing topics contain duplicate titles after normalization. "
                "Rename or remove duplicates, then rerun the migration."
            )
        normalized_titles[normalized_title] = str(topic_id)
        connection.execute(
            topics.update()
            .where(topics.c.id == topic_id)
            .values(normalized_title=normalized_title)
        )

    op.alter_column("topics", "normalized_title", nullable=False)
    op.create_index(
        "ix_topics_normalized_title",
        "topics",
        ["normalized_title"],
        unique=True,
    )
    op.create_check_constraint(
        "ck_topics_research_status",
        "topics",
        "research_status IN "
        "('not_started', 'researching', 'researched', 'research_failed')",
    )

    op.create_table(
        "research_reports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("topic_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["topic_id"], ["topics.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_research_reports_topic_id"),
        "research_reports",
        ["topic_id"],
        unique=False,
    )

    op.create_table(
        "research_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("publisher", sa.String(length=255), nullable=False),
        sa.Column("accessed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["report_id"], ["research_reports.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "report_id",
            "url",
            name="uq_research_sources_report_url",
        ),
    )
    op.create_index(
        op.f("ix_research_sources_report_id"),
        "research_sources",
        ["report_id"],
        unique=False,
    )

    op.create_table(
        "research_claims",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.CheckConstraint(
            "classification IN "
            "('established_fact', 'scholarly_hypothesis', 'legend')",
            name="ck_research_claims_classification",
        ),
        sa.ForeignKeyConstraint(
            ["report_id"], ["research_reports.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_research_claims_report_id"),
        "research_claims",
        ["report_id"],
        unique=False,
    )

    op.create_table(
        "research_claim_sources",
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["claim_id"], ["research_claims.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["source_id"], ["research_sources.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("claim_id", "source_id"),
    )


def downgrade() -> None:
    op.drop_table("research_claim_sources")
    op.drop_index(op.f("ix_research_claims_report_id"), table_name="research_claims")
    op.drop_table("research_claims")
    op.drop_index(op.f("ix_research_sources_report_id"), table_name="research_sources")
    op.drop_table("research_sources")
    op.drop_index(op.f("ix_research_reports_topic_id"), table_name="research_reports")
    op.drop_table("research_reports")
    op.drop_constraint("ck_topics_research_status", "topics", type_="check")
    op.drop_index("ix_topics_normalized_title", table_name="topics")
    op.drop_column("topics", "normalized_title")
