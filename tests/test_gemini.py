import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from backend.app.schemas.research import GroundingCitation
from backend.app.schemas.script import ScriptResearchClaim, ScriptResearchSource
from backend.app.services.gemini import GeminiClient, GeminiError


def test_candidate_generation_uses_structured_json_without_search_grounding():
    response_text = json.dumps(
        {
            "candidates": [
                {
                    "title": "The Antikythera Mechanism",
                    "category": "Ancient technology",
                    "description": "An ancient astronomical device.",
                },
                {
                    "title": "The Library of Ashurbanipal",
                    "category": "Ancient civilizations",
                    "description": "A major ancient royal library.",
                },
            ]
        }
    )

    def handle_request(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "test-key"
        assert request.url.path.endswith("/models/gemini-test:generateContent")
        payload = json.loads(request.content)
        assert "tools" not in payload
        assert (
            payload["generationConfig"]["responseFormat"]["text"]["mimeType"]
            == "APPLICATION_JSON"
        )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": response_text}]}}
                ]
            },
        )

    client = GeminiClient(
        SecretStr("test-key"),
        "gemini-test",
        transport=httpx.MockTransport(handle_request),
    )

    candidates = client.generate_topic_candidates(2, "History", None)

    assert [candidate.title for candidate in candidates] == [
        "The Antikythera Mechanism",
        "The Library of Ashurbanipal",
    ]


def test_research_uses_search_grounding_and_returns_grounded_citations():
    response_text = json.dumps(
        {
            "summary": "A grounded summary of the topic based on museum sources.",
            "claims": [
                {
                    "statement": "A documented historical fact for the topic.",
                    "classification": "established_fact",
                    "source_urls": ["https://www.britishmuseum.org/collection"],
                },
                {
                    "statement": "A hypothesis discussed by scholars.",
                    "classification": "scholarly_hypothesis",
                    "source_urls": ["https://www.metmuseum.org/toah"],
                },
                {
                    "statement": "A popular story described as a legend.",
                    "classification": "legend",
                    "source_urls": ["https://www.britishmuseum.org/collection"],
                },
            ],
        }
    )

    def handle_request(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["tools"] == [{"google_search": {}}]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": response_text}]},
                        "groundingMetadata": {
                            "groundingChunks": [
                                {
                                    "web": {
                                        "title": "British Museum",
                                        "uri": "https://www.britishmuseum.org/collection",
                                    }
                                },
                                {
                                    "web": {
                                        "title": "The Met",
                                        "uri": "https://www.metmuseum.org/toah",
                                    }
                                },
                            ]
                        },
                    }
                ]
            },
        )

    client = GeminiClient(
        SecretStr("test-key"),
        "gemini-test",
        transport=httpx.MockTransport(handle_request),
    )

    draft, citations = client.research_topic(
        title="A historical topic",
        category="History",
        description=None,
    )

    assert len(draft.claims) == 3
    assert citations == [
        GroundingCitation(
            title="British Museum",
            url="https://www.britishmuseum.org/collection",
        ),
        GroundingCitation(
            title="The Met",
            url="https://www.metmuseum.org/toah",
        ),
    ]


def test_gemini_rejects_non_structured_response():
    client = GeminiClient(
        SecretStr("test-key"),
        "gemini-test",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"candidates": []})
        ),
    )

    with pytest.raises(GeminiError, match="no candidate response"):
        client.generate_topic_candidates(1, None, None)


def test_script_generation_uses_structured_json_without_search_grounding():
    claim_id = uuid4()
    narration = [
        "What if an ancient device could predict the heavens? This bronze mechanism, recovered from a shipwreck, still challenges what we know about ancient technology.",
        "Divers discovered its fragments off the Greek island of Antikythera in 1901. The corroded object soon revealed carefully crafted gear wheels.",
        "Its inscriptions and moving parts suggest it tracked celestial cycles, but researchers continue examining how the mechanism worked and who used it.",
        "Today, museum collections and scientific imaging help scholars study tiny details hidden inside the remaining bronze fragments.",
        "Some questions remain unanswered. Its story is not magic, but a remarkable puzzle pieced together through evidence, engineering, and patient research.",
    ]
    response_text = json.dumps(
        {
            "title": "The Machine Beneath the Waves",
            "hook": "What if an ancient device could predict the heavens?",
            "hook_claim_ids": [str(claim_id)],
            "estimated_duration_seconds": 50,
            "scenes": [
                {
                    "scene_order": order,
                    "narration": scene_narration,
                    "estimated_duration_seconds": 10,
                    "visual_prompt": (
                        f"Historically grounded reconstruction of ancient technology, scene {order}."
                    ),
                    "claim_ids": [str(claim_id)],
                }
                for order, scene_narration in enumerate(narration, start=1)
            ],
        }
    )

    def handle_request(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models/gemini-test:generateContent")
        payload = json.loads(request.content)
        assert "tools" not in payload
        assert (
            payload["generationConfig"]["responseFormat"]["text"]["mimeType"]
            == "APPLICATION_JSON"
        )
        assert str(claim_id) in payload["contents"][0]["parts"][0]["text"]
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": response_text}]}}]},
        )

    client = GeminiClient(
        SecretStr("test-key"),
        "gemini-test",
        transport=httpx.MockTransport(handle_request),
    )
    claims = [
        ScriptResearchClaim(
            id=claim_id,
            statement="The mechanism contains a set of bronze gears.",
            classification="established_fact",
            sources=[
                ScriptResearchSource(
                    title="Museum Collection",
                    url="https://www.britishmuseum.org/collection",
                    publisher="britishmuseum.org",
                )
            ],
        )
    ]

    draft = client.generate_script(
        topic_title="The Antikythera Mechanism",
        research_summary="Research summary about the ancient mechanism.",
        research_claims=claims,
    )

    assert len(draft.scenes) == 5
    assert draft.estimated_duration_seconds == 50
