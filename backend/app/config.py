from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    app_name: str = "History Shorts Automation"
    database_url: str = (
        "postgresql+pg8000://history_app:"
        "replace-with-local-password@localhost:55432/history_shorts"
    )
    gemini_api_key: SecretStr | None = None
    gemini_model: str | None = None
    gemini_search_enabled: bool = False
    storage_path: Path = Path("storage")
    piper_tts_url: str | None = None
    piper_voice_id: str | None = None
    piper_model_path: Path | None = None
    piper_model_card_path: Path | None = None
    piper_sentence_silence: float = 0.2

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
