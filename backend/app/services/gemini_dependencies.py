from fastapi import Depends, HTTPException, status

from backend.app.config import settings
from backend.app.services.gemini import GeminiClient


def get_gemini_client() -> GeminiClient:
    if settings.gemini_api_key is None or not settings.gemini_api_key.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gemini API key is not configured.",
        )
    if not settings.gemini_model:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gemini model is not configured.",
        )
    return GeminiClient(settings.gemini_api_key, settings.gemini_model)


def get_research_gemini_client(
    client: GeminiClient = Depends(get_gemini_client),
) -> GeminiClient:
    if not settings.gemini_search_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Grounded research is disabled. Set GEMINI_SEARCH_ENABLED=true "
                "after reviewing Google Search grounding pricing."
            ),
        )
    return client
