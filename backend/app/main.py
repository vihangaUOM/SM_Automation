from fastapi import FastAPI

from backend.app.api import audio, health, research, scripts, topics
from backend.app.config import settings

app = FastAPI(
    title=settings.app_name,
    description="Backend for producing and managing history and mystery Shorts.",
    version="0.1.0",
)

app.include_router(health.router)
app.include_router(topics.router)
app.include_router(research.router)
app.include_router(scripts.router)
app.include_router(audio.router)
