from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class GeneratedAudioRead(BaseModel):
    id: UUID
    script_id: UUID
    voice_id: str
    model_sha256: str
    duration_seconds: float
    sample_rate: int
    channels: int
    sample_width_bytes: int
    created_at: datetime
    download_url: str
