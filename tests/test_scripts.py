from uuid import UUID, uuid4

from fastapi import status
import pytest
from pydantic import ValidationError

from backend.app.main import app
from backend.app.schemas.research import (
    GroundingCitation,
    ResearchClaimDraft,
    ResearchDraft,
)
from backend.app.schemas.script import ScriptDraft, ScriptSceneDraft
from backend.app.services.gemini_dependencies import (
    get_gemini_client,
    get_research_gemini_client,
)


def _draft(claim_ids: list[UUID]) -> ScriptDraft:
    narration = [
        "What if an ancient device could predict the heavens? This bronze mechanism, recovered from a shipwreck, still challenges what we know about ancient technology.",
        "Divers discovered its fragments off the Greek island of Antikythera in 1901. The corroded object soon revealed carefully crafted gear wheels.",
        "Its inscriptions and moving parts suggest it tracked celestial cycles, but researchers continue examining how the mechanism worked and who used it.",
        "Today, museum collections and scientific imaging help scholars study tiny details hidden inside the remaining bronze fragments.",
        "Some questions remain unanswered. Its story is not magic, but a remarkable puzzle pieced together through evidence, engineering, and patient research.",
    ]
    return ScriptDraft(
        title="The Machine Beneath the Waves",
        hook="What if an ancient device could predict the heavens?",
        hook_claim_ids=[claim_ids[0]],
        estimated_duration_seconds=50,
        scenes=[
            ScriptSceneDraft(
                scene_order=index,
                narration=scene_narration,
                estimated_duration_seconds=10,
                visual_prompt=(
                    "Historically grounded cinematic reconstruction, "
                    f"scene {index}, bronze mechanism and ancient Greek setting."
                ),
                claim_ids=[claim_ids[(index - 1) % len(claim_ids)]],
            )
            for index, scene_narration in enumerate(narration, start=1)
        ],
    )


def test_script_generation_persists_scenes_and_source_links(client):
    topic = client.post(
        "/api/topics/",
        json={"title": "The Antikythera Mechanism", "category": "Ancient technology"},
    ).json()
    source_urls = [
        "https://www.britishmuseum.org/collection",
        "https://www.metmuseum.org/toah",
    ]
    research = ResearchDraft(
        summary="Research summary supported by institutional sources for testing.",
        claims=[
            ResearchClaimDraft(
                statement="The mechanism was recovered from a shipwreck.",
                classification="established_fact",
                source_urls=[source_urls[0]],
            ),
            ResearchClaimDraft(
                statement="The device contains complex bronze gearing.",
                classification="established_fact",
                source_urls=[source_urls[1]],
            ),
            ResearchClaimDraft(
                statement="Scholars continue to debate its precise use.",
                classification="scholarly_hypothesis",
                source_urls=source_urls,
            ),
        ],
    )
    citations = [
        GroundingCitation(title="British Museum", url=source_urls[0]),
        GroundingCitation(title="The Metropolitan Museum of Art", url=source_urls[1]),
    ]

    class FakeGemini:
        def research_topic(self, title, category, description):
            assert title == "The Antikythera Mechanism"
            assert category == "Ancient technology"
            assert description is None
            return research, citations

        def generate_script(self, topic_title, research_summary, research_claims):
            assert topic_title == "The Antikythera Mechanism"
            assert research_summary == research.summary
            assert all(claim.sources for claim in research_claims)
            return _draft([claim.id for claim in research_claims])

    fake = FakeGemini()
    app.dependency_overrides[get_research_gemini_client] = lambda: fake
    app.dependency_overrides[get_gemini_client] = lambda: fake
    researched = client.post(f"/api/research/topics/{topic['id']}")
    assert researched.status_code == status.HTTP_201_CREATED

    generated = client.post(f"/api/scripts/topics/{topic['id']}")

    assert generated.status_code == status.HTTP_201_CREATED, generated.text
    result = generated.json()
    assert result["estimated_duration_seconds"] == 50
    assert len(result["scenes"]) == 5
    assert [scene["scene_order"] for scene in result["scenes"]] == [1, 2, 3, 4, 5]
    assert all(scene["claims"][0]["sources"] for scene in result["scenes"])
    assert client.get(f"/api/scripts/topics/{topic['id']}").json()["id"] == result["id"]


def test_script_draft_rejects_mismatched_scene_duration():
    draft = _draft([uuid4(), uuid4(), uuid4()])
    data = draft.model_dump()
    data["scenes"][0]["estimated_duration_seconds"] = 9

    with pytest.raises(ValidationError, match="scene durations must sum"):
        ScriptDraft.model_validate(data)
