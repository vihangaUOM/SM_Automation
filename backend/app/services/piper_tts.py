import hashlib
import io
import wave
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx


class PiperConfigurationError(ValueError):
    pass


class PiperSynthesisError(RuntimeError):
    pass


class PiperUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class GeneratedWav:
    path: Path
    duration_seconds: float
    sample_rate: int
    channels: int
    sample_width_bytes: int
    model_sha256: str


def synthesize_narration(
    narration: str,
    piper_url: str | None,
    voice_id: str | None,
    model_path: Path | None,
    model_card_path: Path | None,
    output_directory: Path,
    audio_id: UUID,
    sentence_silence: float,
    transport: httpx.BaseTransport | None = None,
) -> GeneratedWav:
    if not narration.strip():
        raise PiperSynthesisError("Script narration is empty.")
    if not piper_url or not voice_id or model_path is None or model_card_path is None:
        raise PiperConfigurationError(
            "Configure PIPER_TTS_URL, PIPER_VOICE_ID, PIPER_MODEL_PATH, and "
            "PIPER_MODEL_CARD_PATH after approving a voice."
        )
    try:
        parsed_url = urlsplit(piper_url)
    except ValueError as exc:
        raise PiperConfigurationError("PIPER_TTS_URL is not a valid URL.") from exc
    if parsed_url.scheme != "http" or parsed_url.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    } or parsed_url.username or parsed_url.password:
        raise PiperConfigurationError(
            "PIPER_TTS_URL must point to a local Piper server."
        )
    if not model_path.is_file():
        raise PiperConfigurationError("Configured Piper model file does not exist.")
    if not model_card_path.is_file():
        raise PiperConfigurationError("Configured Piper voice MODEL_CARD does not exist.")
    if sentence_silence < 0:
        raise PiperConfigurationError("PIPER_SENTENCE_SILENCE cannot be negative.")

    output_directory.mkdir(parents=True, exist_ok=True)
    output_path = output_directory / f"{audio_id}.wav"
    temporary_path = output_directory / f".{audio_id}.tmp.wav"
    try:
        with httpx.Client(
            base_url=piper_url,
            timeout=180.0,
            transport=transport,
        ) as client:
            response = client.post(
                "/synthesize",
                json={
                    "text": narration,
                    "voice": voice_id,
                    "sentence_silence": sentence_silence,
                },
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise PiperSynthesisError(
            f"Piper server returned HTTP {exc.response.status_code}."
        ) from exc
    except httpx.RequestError as exc:
        raise PiperUnavailableError("Could not connect to the local Piper server.") from exc

    try:
        with wave.open(io.BytesIO(response.content), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            frames = wav_file.getnframes()
            if (
                wav_file.getcomptype() != "NONE"
                or channels != 1
                or sample_width != 2
                or sample_rate <= 0
                or frames <= 0
            ):
                raise PiperSynthesisError(
                    "Piper produced an invalid or empty PCM WAV file."
                )
            duration_seconds = frames / sample_rate
        model_sha256 = _sha256_file(model_path)
        temporary_path.write_bytes(response.content)
        temporary_path.replace(output_path)
    except (OSError, EOFError, wave.Error, RuntimeError, ValueError) as exc:
        temporary_path.unlink(missing_ok=True)
        if isinstance(exc, PiperSynthesisError):
            raise
        raise PiperSynthesisError("Piper failed to generate a valid WAV file.") from exc

    return GeneratedWav(
        path=output_path,
        duration_seconds=duration_seconds,
        sample_rate=sample_rate,
        channels=channels,
        sample_width_bytes=sample_width,
        model_sha256=model_sha256,
    )


def _sha256_file(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as model_file:
        for chunk in iter(lambda: model_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
