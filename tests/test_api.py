from http import HTTPStatus
from uuid import uuid4

from fastapi import status

from backend.app.main import app
from backend.app.config import settings
from backend.app.schemas.research import (
    GroundingCitation,
    ResearchClaimDraft,
    ResearchDraft,
    TopicCandidate,
)
from backend.app.services.gemini_dependencies import (
    get_gemini_client,
    get_research_gemini_client,
)


def test_health_endpoints(client):
    health = client.get("/health")
    database_health = client.get("/health/database")

    assert health.status_code == status.HTTP_200_OK
    assert health.json() == {"status": "ok"}
    assert database_health.status_code == status.HTTP_200_OK
    assert database_health.json() == {"status": "ok", "database": "connected"}


def test_topic_crud(client):
    created = client.post(
        "/api/topics/",
        json={
            "title": "  The Antikythera Mechanism  ",
            "category": "  Ancient inventions  ",
            "description": "An ancient Greek astronomical device.",
        },
    )

    assert created.status_code == status.HTTP_201_CREATED
    topic = created.json()
    assert topic["title"] == "The Antikythera Mechanism"
    assert topic["category"] == "Ancient inventions"
    assert topic["research_status"] == "not_started"

    topic_id = topic["id"]
    fetched = client.get(f"/api/topics/{topic_id}")
    assert fetched.status_code == status.HTTP_200_OK
    assert fetched.json()["id"] == topic_id

    listed = client.get("/api/topics/")
    assert listed.status_code == status.HTTP_200_OK
    assert [item["id"] for item in listed.json()] == [topic_id]

    updated = client.patch(
        f"/api/topics/{topic_id}",
        json={"title": "The Antikythera Device"},
    )
    assert updated.status_code == status.HTTP_200_OK
    assert updated.json()["title"] == "The Antikythera Device"

    deleted = client.delete(f"/api/topics/{topic_id}")
    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    assert client.get(f"/api/topics/{topic_id}").status_code == status.HTTP_404_NOT_FOUND


def test_topic_validation_and_not_found(client):
    blank_title = client.post("/api/topics/", json={"title": "  "})
    assert blank_title.status_code == HTTPStatus.UNPROCESSABLE_ENTITY

    missing = client.get(f"/api/topics/{uuid4()}")
    assert missing.status_code == status.HTTP_404_NOT_FOUND

    invalid_id = client.get("/api/topics/not-a-uuid")
    assert invalid_id.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_topic_list_pagination(client):
    for title in ("First", "Second", "Third"):
        response = client.post("/api/topics/", json={"title": title})
        assert response.status_code == status.HTTP_201_CREATED

    page = client.get("/api/topics/?offset=1&limit=1")
    assert page.status_code == status.HTTP_200_OK
    assert len(page.json()) == 1

    invalid_limit = client.get("/api/topics/?limit=101")
    assert invalid_limit.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_topic_update_requires_at_least_one_field(client):
    topic = client.post("/api/topics/", json={"title": "Lost city"})
    topic_id = topic.json()["id"]

    empty_update = client.patch(f"/api/topics/{topic_id}", json={})
    null_title = client.patch(f"/api/topics/{topic_id}", json={"title": None})

    assert empty_update.status_code == status.HTTP_400_BAD_REQUEST
    assert null_title.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_topic_duplicate_detection(client):
    created = client.post("/api/topics/", json={"title": "Lost   City"})
    assert created.status_code == status.HTTP_201_CREATED

    duplicate = client.post("/api/topics/", json={"title": "  lost city "})
    assert duplicate.status_code == status.HTTP_409_CONFLICT


def test_topic_update_rejects_duplicate_title(client):
    first = client.post("/api/topics/", json={"title": "First topic"})
    second = client.post("/api/topics/", json={"title": "Second topic"})

    duplicate = client.patch(
        f"/api/topics/{second.json()['id']}",
        json={"title": first.json()["title"]},
    )

    assert duplicate.status_code == status.HTTP_409_CONFLICT


def test_candidate_generation_skips_database_and_batch_duplicates(client):
    existing = client.post("/api/topics/", json={"title": "The Lost City"})
    assert existing.status_code == status.HTTP_201_CREATED

    class FakeGemini:
        def generate_topic_candidates(self, count, category, focus):
            assert count == 3
            assert category is None
            assert focus is None
            return [
                TopicCandidate(
                    title=" the lost city ",
                    category="Archaeology",
                    description="An existing idea.",
                ),
                TopicCandidate(
                    title="The Antikythera Mechanism",
                    category="Ancient technology",
                    description="Explore an ancient astronomical device.",
                ),
                TopicCandidate(
                    title="  THE ANTIKYTHERA MECHANISM ",
                    category="Ancient technology",
                    description="A duplicate idea.",
                ),
            ]

    app.dependency_overrides[get_gemini_client] = lambda: FakeGemini()
    response = client.post("/api/research/candidates", json={"count": 3})

    assert response.status_code == status.HTTP_201_CREATED
    result = response.json()
    assert [topic["title"] for topic in result["created"]] == [
        "The Antikythera Mechanism"
    ]
    assert len(result["skipped_duplicate_titles"]) == 2


def test_research_report_persists_claims_sources_and_status(client):
    topic = client.post(
        "/api/topics/",
        json={"title": "The Antikythera Mechanism", "category": "Ancient technology"},
    ).json()
    source_urls = [
        "https://www.britishmuseum.org/collection",
        "https://www.metmuseum.org/toah",
    ]
    draft = ResearchDraft(
        summary="Research summary supported by two institutional sources.",
        claims=[
            ResearchClaimDraft(
                statement="The mechanism dates to the Hellenistic period.",
                classification="established_fact",
                source_urls=[source_urls[0]],
            ),
            ResearchClaimDraft(
                statement="Its intended use is actively studied.",
                classification="scholarly_hypothesis",
                source_urls=[source_urls[1]],
            ),
            ResearchClaimDraft(
                statement="Some popular stories about it are legends.",
                classification="legend",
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
            return draft, citations

    app.dependency_overrides[get_research_gemini_client] = lambda: FakeGemini()
    response = client.post(f"/api/research/topics/{topic['id']}")

    assert response.status_code == status.HTTP_201_CREATED
    report = response.json()
    assert len(report["sources"]) == 2
    assert {claim["classification"] for claim in report["claims"]} == {
        "established_fact",
        "scholarly_hypothesis",
        "legend",
    }
    assert all(claim["source_ids"] for claim in report["claims"])
    assert client.get(f"/api/research/topics/{topic['id']}").json()["id"] == report["id"]
    assert client.get(f"/api/topics/{topic['id']}").json()["research_status"] == "researched"


def test_research_rejects_uncited_sources_and_records_failure(client):
    topic = client.post("/api/topics/", json={"title": "A mystery"}).json()
    draft = ResearchDraft(
        summary="A sufficiently long summary for a failed validation test.",
        claims=[
            ResearchClaimDraft(
                statement="A claim with a source that was not grounded.",
                classification="established_fact",
                source_urls=["https://example.com/fabricated"],
            ),
            ResearchClaimDraft(
                statement="A second claim with evidence.",
                classification="scholarly_hypothesis",
                source_urls=["https://www.britishmuseum.org/collection"],
            ),
            ResearchClaimDraft(
                statement="A third claim with evidence.",
                classification="legend",
                source_urls=["https://www.metmuseum.org/toah"],
            ),
        ],
    )
    citations = [
        GroundingCitation(
            title="British Museum",
            url="https://www.britishmuseum.org/collection",
        ),
        GroundingCitation(
            title="The Metropolitan Museum of Art",
            url="https://www.metmuseum.org/toah",
        ),
    ]

    class FakeGemini:
        def research_topic(self, title, category, description):
            assert title == "A mystery"
            assert category is None
            assert description is None
            return draft, citations

    app.dependency_overrides[get_research_gemini_client] = lambda: FakeGemini()
    response = client.post(f"/api/research/topics/{topic['id']}")

    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert client.get(f"/api/topics/{topic['id']}").json()["research_status"] == "research_failed"


def test_grounded_research_is_disabled_by_default(client, monkeypatch):
    topic = client.post("/api/topics/", json={"title": "Awaiting research"}).json()
    monkeypatch.setattr(settings, "gemini_search_enabled", False)
    app.dependency_overrides[get_gemini_client] = lambda: object()

    response = client.post(f"/api/research/topics/{topic['id']}")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert client.get(f"/api/topics/{topic['id']}").json()["research_status"] == "not_started"
