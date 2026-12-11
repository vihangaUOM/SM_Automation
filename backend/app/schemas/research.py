from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.topic import TopicRead

ClaimClassification = Literal[
    "established_fact",
    "scholarly_hypothesis",
    "legend",
]


class TopicCandidateRequest(BaseModel):
    count: int = Field(default=5, ge=1, le=10)
    category: str | None = Field(default=None, max_length=100)
    focus: str | None = Field(default=None, max_length=300)

    @field_validator("category", "focus")
    @classmethod
    def optional_text_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class TopicCandidate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=1000)

    @field_validator("title", "category", "description")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value


class TopicCandidates(BaseModel):
    candidates: list[TopicCandidate] = Field(min_length=1, max_length=10)


class TopicCandidateGenerationResult(BaseModel):
    created: list[TopicRead]
    skipped_duplicate_titles: list[str]


class ResearchClaimDraft(BaseModel):
    statement: str = Field(min_length=10, max_length=2000)
    classification: ClaimClassification
    source_urls: list[str] = Field(min_length=1, max_length=5)

    @field_validator("statement")
    @classmethod
    def statement_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("claim statement must not be blank")
        return value


class ResearchDraft(BaseModel):
    summary: str = Field(min_length=20, max_length=5000)
    claims: list[ResearchClaimDraft] = Field(min_length=3, max_length=15)


class GroundingCitation(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(min_length=1, max_length=2048)


class ResearchSourceRead(BaseModel):
    id: UUID
    title: str
    url: str
    publisher: str
    accessed_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ResearchClaimRead(BaseModel):
    id: UUID
    statement: str
    classification: ClaimClassification
    source_ids: list[UUID]


class ResearchReportRead(BaseModel):
    id: UUID
    topic_id: UUID
    summary: str
    created_at: datetime
    claims: list[ResearchClaimRead]
    sources: list[ResearchSourceRead]
