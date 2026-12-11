from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.database.base import Base
from backend.app.models.audio import GeneratedAudio
from backend.app.models.research import ResearchClaim
from backend.app.models.topic import utc_now

generated_script_hook_claims = Table(
    "generated_script_hook_claims",
    Base.metadata,
    Column(
        "script_id",
        Uuid(as_uuid=True),
        ForeignKey("generated_scripts.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "claim_id",
        Uuid(as_uuid=True),
        ForeignKey("research_claims.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)

generated_script_scene_claims = Table(
    "generated_script_scene_claims",
    Base.metadata,
    Column(
        "scene_id",
        Uuid(as_uuid=True),
        ForeignKey("generated_script_scenes.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "claim_id",
        Uuid(as_uuid=True),
        ForeignKey("research_claims.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class GeneratedScript(Base):
    __tablename__ = "generated_scripts"
    __table_args__ = (
        CheckConstraint(
            "estimated_duration_seconds BETWEEN 45 AND 60",
            name="ck_generated_scripts_duration",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    topic_id: Mapped[UUID] = mapped_column(
        ForeignKey("topics.id", ondelete="CASCADE"), nullable=False, index=True
    )
    research_report_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    hook: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    hook_claims: Mapped[list[ResearchClaim]] = relationship(
        secondary=generated_script_hook_claims,
    )
    scenes: Mapped[list["GeneratedScriptScene"]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="GeneratedScriptScene.scene_order",
    )
    audio_generations: Mapped[list[GeneratedAudio]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class GeneratedScriptScene(Base):
    __tablename__ = "generated_script_scenes"
    __table_args__ = (
        CheckConstraint("scene_order > 0", name="ck_generated_script_scenes_order"),
        CheckConstraint(
            "estimated_duration_seconds > 0",
            name="ck_generated_script_scenes_duration",
        ),
        UniqueConstraint(
            "script_id",
            "scene_order",
            name="uq_generated_script_scenes_order",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    script_id: Mapped[UUID] = mapped_column(
        ForeignKey("generated_scripts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scene_order: Mapped[int] = mapped_column(Integer, nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    visual_prompt: Mapped[str] = mapped_column(Text, nullable=False)

    script: Mapped[GeneratedScript] = relationship(back_populates="scenes")
    claims: Mapped[list[ResearchClaim]] = relationship(
        secondary=generated_script_scene_claims,
    )
