from backend.app.schemas.research import GroundingCitation, ResearchClaimDraft, ResearchDraft
from backend.app.services.research_validation import validate_grounded_research


def test_grounding_redirect_urls_match_trusted_publisher_citations():
    draft = ResearchDraft(
        summary="Research summary with claims tied to institutional sources.",
        claims=[
            ResearchClaimDraft(
                statement="A documented claim about the historical topic.",
                classification="established_fact",
                source_urls=["https://www.britishmuseum.org/collection/object/example"],
            ),
            ResearchClaimDraft(
                statement="A scholarly hypothesis about the topic.",
                classification="scholarly_hypothesis",
                source_urls=["https://www.metmuseum.org/toah/hd/example"],
            ),
            ResearchClaimDraft(
                statement="A legend associated with the topic.",
                classification="legend",
                source_urls=["https://www.britishmuseum.org/collection/object/example"],
            ),
        ],
    )
    citations = [
        GroundingCitation(
            title="britishmuseum.org",
            url="https://vertexaisearch.cloud.google.com/grounding-api-redirect/source-1",
        ),
        GroundingCitation(
            title="metmuseum.org",
            url="https://vertexaisearch.cloud.google.com/grounding-api-redirect/source-2",
        ),
    ]

    validated = validate_grounded_research(draft, citations)

    assert {source.publisher for source in validated.sources} == {
        "britishmuseum.org",
        "metmuseum.org",
    }
    assert all(
        source.url.startswith("https://www.")
        for source in validated.sources
    )
