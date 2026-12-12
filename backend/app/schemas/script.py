import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.schemas.research import ClaimClassification, ResearchSourceRead


class StrictScriptModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScriptResearchSource(StrictScriptModel):
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(min_length=1, max_length=2048)
    publisher: str = Field(min_length=1, max_length=255)


class ScriptResearchClaim(StrictScriptModel):
    id: UUID
    statement: str = Field(min_length=10, max_length=2000)
    classification: ClaimClassification
    sources: list[ScriptResearchSource] = Field(min_length=1, max_length=5)


class ScriptSceneDraft(StrictScriptModel):
    scene_order: int = Field(ge=1, le=8)
    narration: str = Field(min_length=5, max_length=1000)
    estimated_duration_seconds: int = Field(ge=1, le=60)
    visual_prompt: str = Field(min_length=20, max_length=2000)
    claim_ids: list[UUID] = Field(min_length=1, max_length=10)

    @field_validator("narration", "visual_prompt")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @field_validator("claim_ids")
    @classmethod
    def claim_ids_must_be_unique(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("claim_ids must be unique")
        return value


class ScriptDraft(StrictScriptModel):
    title: str = Field(min_length=1, max_length=200)
    hook: str = Field(min_length=10, max_length=500)
    hook_claim_ids: list[UUID] = Field(min_length=1, max_length=10)
    estimated_duration_seconds: int = Field(ge=45, le=60)
    scenes: list[ScriptSceneDraft] = Field(min_length=4, max_length=8)

    @field_validator("title", "hook")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value must not be blank")
        return value

    @field_validator("hook_claim_ids")
    @classmethod
    def hook_claim_ids_must_be_unique(cls, value: list[UUID]) -> list[UUID]:
        if len(value) != len(set(value)):
            raise ValueError("hook_claim_ids must be unique")
        return value

    @model_validator(mode="after")
    def validate_script_pacing_and_order(self) -> "ScriptDraft":
        if [scene.scene_order for scene in self.scenes] != list(
            range(1, len(self.scenes) + 1)
        ):
            raise ValueError("scene_order must be sequential starting at 1")
        if (
            sum(scene.estimated_duration_seconds for scene in self.scenes)
            != self.estimated_duration_seconds
        ):
            raise ValueError("scene durations must sum to the script duration")
        if not self.scenes[0].narration.casefold().startswith(self.hook.casefold()):
            raise ValueError("the hook must be the opening of the first scene narration")

        words = re.findall(
            r"\b[\w'-]+\b",
            " ".join(scene.narration for scene in self.scenes),
        )
        if not 90 <= len(words) <= 165:
            raise ValueError("narration must contain 90 to 165 words for short pacing")
        return self


class ScriptFactClaimRead(BaseModel):
    id: UUID
    statement: str
    classification: ClaimClassification
    sources: list[ResearchSourceRead]


class GeneratedScriptSceneRead(BaseModel):
    scene_order: int
    narration: str
    estimated_duration_seconds: int
    visual_prompt: str
    claims: list[ScriptFactClaimRead]


class GeneratedScriptRead(BaseModel):
    id: UUID
    topic_id: UUID
    research_report_id: UUID
    title: str
    hook: str
    narration: str
    estimated_duration_seconds: int
    created_at: datetime
    hook_claims: list[ScriptFactClaimRead]
    scenes: list[GeneratedScriptSceneRead]


class VisualPlanScene(BaseModel):
    scene_order: int
    visual_prompt: str
    narration: str
    estimated_start_seconds: int
    estimated_end_seconds: int
    image_url: str | None = None


class VisualPlanRead(BaseModel):
    script_id: UUID
    title: str
    aspect_ratio: str = "9:16"
    estimated_duration_seconds: int
    scenes: list[VisualPlanScene]
