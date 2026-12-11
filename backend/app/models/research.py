from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database.base import Base
from backend.app.models.topic import utc_now

if TYPE_CHECKING:
    from backend.app.models.topic import Topic

research_claim_sources = Table(
    "research_claim_sources",
    Base.metadata,
    Column(
        "claim_id",
        Uuid(as_uuid=True),
        ForeignKey("research_claims.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "source_id",
        Uuid(as_uuid=True),
        ForeignKey("research_sources.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class ResearchReport(Base):
    __tablename__ = "research_reports"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    topic_id: Mapped[UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), nullable=False, index=True
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    topic: Mapped["Topic"] = relationship(back_populates="research_reports")
    sources: Mapped[list["ResearchSource"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    claims: Mapped[list["ResearchClaim"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ResearchSource(Base):
    __tablename__ = "research_sources"
    __table_args__ = (
        UniqueConstraint("report_id", "url", name="uq_research_sources_report_url"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    publisher: Mapped[str] = mapped_column(String(255), nullable=False)
    accessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    report: Mapped[ResearchReport] = relationship(back_populates="sources")
    claims: Mapped[list["ResearchClaim"]] = relationship(
        secondary=research_claim_sources,
        back_populates="sources",
    )


class ResearchClaim(Base):
    __tablename__ = "research_claims"
    __table_args__ = (
        CheckConstraint(
            "classification IN "
            "('established_fact', 'scholarly_hypothesis', 'legend')",
            name="ck_research_claims_classification",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    report_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    classification: Mapped[str] = mapped_column(String(32), nullable=False)

    report: Mapped[ResearchReport] = relationship(back_populates="claims")
    sources: Mapped[list[ResearchSource]] = relationship(
        secondary=research_claim_sources,
        back_populates="claims",
    )
