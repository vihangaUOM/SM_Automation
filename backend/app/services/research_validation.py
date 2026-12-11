from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from backend.app.schemas.research import GroundingCitation, ResearchDraft

TRUSTED_DOMAIN_SUFFIXES = (
    ".ac.uk",
    ".edu",
    ".edu.au",
    ".gc.ca",
    ".gov",
    ".gov.au",
    ".gov.uk",
)
TRUSTED_DOMAINS = frozenset(
    {
        "archaeology.org",
        "bl.uk",
        "britannica.com",
        "britishmuseum.org",
        "jstor.org",
        "metmuseum.org",
        "nationalarchives.gov.uk",
        "nature.com",
        "ox.ac.uk",
        "si.edu",
        "smithsonianmag.com",
        "unesco.org",
    }
)
PUBLISHER_TITLE_DOMAINS = {
    "british museum": "britishmuseum.org",
    "british library": "bl.uk",
    "met": "metmuseum.org",
    "metropolitan museum of art": "metmuseum.org",
    "smithsonian": "si.edu",
    "smithsonian institution": "si.edu",
    "unesco": "unesco.org",
}


class ResearchValidationError(ValueError):
    pass


@dataclass(frozen=True)
class ValidatedSource:
    title: str
    url: str
    publisher: str


@dataclass(frozen=True)
class ValidatedClaim:
    statement: str
    classification: str
    source_urls: tuple[str, ...]


@dataclass(frozen=True)
class ValidatedResearch:
    summary: str
    claims: tuple[ValidatedClaim, ...]
    sources: tuple[ValidatedSource, ...]


def canonicalize_url(url: str) -> str | None:
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None

    try:
        hostname = parsed.hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    netloc = hostname if port is None else f"{hostname}:{port}"
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.lower(), netloc, path, parsed.query, ""))


def trusted_publisher(url: str) -> str | None:
    canonical_url = canonicalize_url(url)
    if canonical_url is None:
        return None
    host = urlsplit(canonical_url).hostname
    if host is None:
        return None
    if host.startswith("www."):
        host = host[4:]
    if host in TRUSTED_DOMAINS or any(
        host.endswith(suffix) for suffix in TRUSTED_DOMAIN_SUFFIXES
    ):
        return host
    return None


def _citation_publisher(citation: GroundingCitation) -> str | None:
    publisher = trusted_publisher(citation.url)
    if publisher is not None:
        return publisher

    title = citation.title.strip()
    mapped_domain = PUBLISHER_TITLE_DOMAINS.get(title.casefold())
    if mapped_domain is not None:
        return mapped_domain
    title_url = title if "://" in title else f"https://{title}"
    return trusted_publisher(title_url)


def validate_grounded_research(
    draft: ResearchDraft,
    grounding_citations: list[GroundingCitation],
) -> ValidatedResearch:
    grounded_sources: dict[str, ValidatedSource] = {}
    sources_by_publisher: dict[str, ValidatedSource] = {}
    for citation in grounding_citations:
        url = canonicalize_url(citation.url)
        publisher = _citation_publisher(citation)
        if publisher is not None:
            source = ValidatedSource(
                title=citation.title.strip() or publisher,
                url=url or citation.url,
                publisher=publisher,
            )
            if url is not None:
                grounded_sources.setdefault(url, source)
            sources_by_publisher.setdefault(publisher, source)

    used_urls: set[str] = set()
    claims: list[ValidatedClaim] = []
    for claim in draft.claims:
        claim_urls: list[str] = []
        for source_url in claim.source_urls:
            canonical_url = canonicalize_url(source_url)
            publisher = trusted_publisher(source_url)
            grounded_source = (
                grounded_sources.get(canonical_url) if canonical_url is not None else None
            )
            if grounded_source is None and publisher is not None:
                citation_source = sources_by_publisher.get(publisher)
                if citation_source is not None:
                    grounded_source = ValidatedSource(
                        title=citation_source.title,
                        url=canonical_url or source_url,
                        publisher=publisher,
                    )
            if grounded_source is None:
                raise ResearchValidationError(
                    "A research claim cited a source not returned by grounded search."
                )
            if grounded_source.url not in claim_urls:
                claim_urls.append(grounded_source.url)
                grounded_sources.setdefault(grounded_source.url, grounded_source)
        if not claim_urls:
            raise ResearchValidationError("Every claim must cite a grounded source.")
        used_urls.update(claim_urls)
        claims.append(
            ValidatedClaim(
                statement=claim.statement,
                classification=claim.classification,
                source_urls=tuple(claim_urls),
            )
        )

    if len(used_urls) < 2:
        raise ResearchValidationError(
            "Research must cite at least two distinct trusted sources."
        )

    return ValidatedResearch(
        summary=draft.summary,
        claims=tuple(claims),
        sources=tuple(grounded_sources[url] for url in sorted(used_urls)),
    )
