import io
import json
import wave
from uuid import uuid4

from fastapi import status
import httpx
import pytest

from backend.app.config import settings
from backend.app.main import app
from backend.app.schemas.research import (
    GroundingCitation,
    ResearchClaimDraft,
    ResearchDraft,
)
from backend.app.services.gemini_dependencies import (
    get_gemini_client,
    get_research_gemini_client,
)
from backend.app.services.piper_tts import (
    GeneratedWav,
    PiperConfigurationError,
    synthesize_narration,
)
from tests.test_scripts import _draft


def _wav_bytes() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(22050)
        wav_file.writeframes(b"\x00\x00" * 22050)
    return output.getvalue()


def test_piper_client_saves_measured_wav_and_model_checksum(tmp_path):
    model_path = tmp_path / "voice.onnx"
    model_card_path = tmp_path / "MODEL_CARD"
    model_path.write_bytes(b"test model")
    model_card_path.write_text("Test license", encoding="utf-8")
    wav_data = _wav_bytes()

    def handle_request(request: httpx.Request) -> httpx.Response:
        assert request.url == "http://127.0.0.1:5000/synthesize"
        assert json.loads(request.read()) == {
            "text": "Test narration.",
            "voice": "en_US-test",
            "sentence_silence": 0.2,
        }
        return httpx.Response(200, content=wav_data)

    generated = synthesize_narration(
        narration="Test narration.",
        piper_url="http://127.0.0.1:5000",
        voice_id="en_US-test",
        model_path=model_path,
        model_card_path=model_card_path,
        output_directory=tmp_path / "audio",
        audio_id=uuid4(),
        sentence_silence=0.2,
        transport=httpx.MockTransport(handle_request),
    )

    assert generated.path.read_bytes() == wav_data
    assert generated.duration_seconds == 1
    assert generated.sample_rate == 22050
    assert generated.channels == 1
    assert generated.sample_width_bytes == 2
    assert len(generated.model_sha256) == 64


def test_piper_client_rejects_non_local_server(tmp_path):
    model_path = tmp_path / "voice.onnx"
    model_card_path = tmp_path / "MODEL_CARD"
    model_path.write_bytes(b"test model")
    model_card_path.write_text("Test license", encoding="utf-8")

    with pytest.raises(PiperConfigurationError, match="local Piper server"):
        synthesize_narration(
            narration="Test narration.",
            piper_url="https://tts.example.com",
            voice_id="en_US-test",
            model_path=model_path,
            model_card_path=model_card_path,
            output_directory=tmp_path / "audio",
            audio_id=uuid4(),
            sentence_silence=0.2,
        )


def test_audio_generation_returns_measured_wav_and_download(client, tmp_path, monkeypatch):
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
            return _draft([claim.id for claim in research_claims])

    model_path = tmp_path / "approved-voice.onnx"
    model_card_path = tmp_path / "MODEL_CARD"
    model_path.write_bytes(b"test model")
    model_card_path.write_text("Test license", encoding="utf-8")
    monkeypatch.setattr(settings, "piper_voice_id", "en_US-test")
    monkeypatch.setattr(settings, "piper_model_path", model_path)
    monkeypatch.setattr(settings, "piper_model_card_path", model_card_path)
    monkeypatch.setattr(settings, "piper_tts_url", "http://127.0.0.1:5001")
    monkeypatch.setattr(settings, "storage_path", tmp_path / "storage")
    wav_data = _wav_bytes()

    def fake_synthesize_narration(
        narration,
        piper_url,
        voice_id,
        model_path,
        model_card_path,
        output_directory,
        audio_id,
        sentence_silence,
    ):
        assert "Antikythera" in narration
        assert piper_url == "http://127.0.0.1:5001"
        assert voice_id == "en_US-test"
        assert model_path.is_file()
        assert model_card_path.is_file()
        assert sentence_silence == 0.2
        output_directory.mkdir(parents=True, exist_ok=True)
        output_path = output_directory / f"{audio_id}.wav"
        output_path.write_bytes(wav_data)
        return GeneratedWav(
            path=output_path,
            duration_seconds=1,
            sample_rate=22050,
            channels=1,
            sample_width_bytes=2,
            model_sha256="a" * 64,
        )

    monkeypatch.setattr("backend.app.api.audio.synthesize_narration", fake_synthesize_narration)

    fake = FakeGemini()
    app.dependency_overrides[get_research_gemini_client] = lambda: fake
    app.dependency_overrides[get_gemini_client] = lambda: fake
    researched = client.post(f"/api/research/topics/{topic['id']}")
    assert researched.status_code == status.HTTP_201_CREATED
    script = client.post(f"/api/scripts/topics/{topic['id']}")
    assert script.status_code == status.HTTP_201_CREATED

    generated = client.post(f"/api/scripts/{script.json()['id']}/audio")

    assert generated.status_code == status.HTTP_201_CREATED, generated.text
    audio = generated.json()
    assert audio["voice_id"] == "en_US-test"
    assert audio["duration_seconds"] == 1
    assert audio["sample_rate"] == 22050
    assert len(audio["model_sha256"]) == 64

    download = client.get(audio["download_url"])
    assert download.status_code == status.HTTP_200_OK
    assert download.headers["content-type"] == "audio/wav"
    assert download.content.startswith(b"RIFF")
    assert client.get(
        f"/api/scripts/{script.json()['id']}/audio/metadata"
    ).json()["id"] == audio["id"]
