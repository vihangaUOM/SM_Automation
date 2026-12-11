# History & Mystery Shorts Automation

An automation platform for researching historical topics, creating English narration and visuals, rendering vertical Shorts, and managing YouTube publishing.

## Requirements

- Python 3.12 or newer
- Git
- FFmpeg
- PostgreSQL 17, installed locally or run in a Docker container
- Docker Desktop (when using PostgreSQL in a container)

## Create the development environment

From the repository root in PowerShell:

```powershell
if (-not (Test-Path .\venv)) { py -3 -m venv venv }
.\venv\Scripts\Activate.ps1
python --version
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Python 3.12 or newer is supported. This workspace currently uses Python 3.15.2.

Keep actual API keys, passwords, and OAuth files in `.env` or another secure location; never commit them.

## Start the local database

The app uses PostgreSQL. Start a local container, then create a restricted application role and database. Use separate alphanumeric admin and app passwords for this local setup so the app password can be placed in the connection URL without URL-encoding:

```powershell
$env:POSTGRES_PASSWORD = Read-Host "Choose a local PostgreSQL admin password using letters and numbers"
$env:HISTORY_APP_PASSWORD = Read-Host "Choose a separate app password using letters and numbers"
docker run --name history-shorts-db --detach --restart unless-stopped `
  --publish 127.0.0.1:55432:5432 `
  --env POSTGRES_USER=postgres `
  --env "POSTGRES_PASSWORD=$env:POSTGRES_PASSWORD" `
  --env POSTGRES_DB=postgres `
  --volume history-shorts-postgres:/var/lib/postgresql/data `
  postgres:17

docker exec history-shorts-db psql -U postgres -d postgres `
  -c "CREATE ROLE history_app LOGIN PASSWORD '$env:HISTORY_APP_PASSWORD' NOSUPERUSER NOCREATEDB NOCREATEROLE;"
docker exec history-shorts-db psql -U postgres -d postgres `
  -c "CREATE DATABASE history_shorts OWNER history_app;"
```

Set `DATABASE_URL` in `.env` to:

```text
postgresql+pg8000://history_app:<your-local-password>@localhost:55432/history_shorts
```

Replace the placeholder with the app password. `POSTGRES_ADMIN_PASSWORD` in `.env` is for local database administration; `DATABASE_URL` uses the restricted application role. Keep `.env` uncommitted. The database is bound to localhost; do not expose its port publicly.

## Migrate and run the backend

```powershell
alembic upgrade head
uvicorn backend.app.main:app --reload
```

Open <http://127.0.0.1:8000/health> for the application health check, <http://127.0.0.1:8000/health/database> to verify PostgreSQL connectivity, or <http://127.0.0.1:8000/docs> for the interactive API documentation.

## Run tests

```powershell
pytest
```

The API tests use an isolated in-memory SQLite database. The application and migrations use PostgreSQL.

## Phase 1 endpoints

- `GET /health`
- `GET /health/database`
- `POST /api/topics/`
- `GET /api/topics/` (supports `offset` and `limit`)
- `GET /api/topics/{topic_id}`
- `PATCH /api/topics/{topic_id}`
- `DELETE /api/topics/{topic_id}`

## Phase 2 — Topic ideas and research

- `POST /api/research/candidates` generates and saves topic suggestions. Body example: `{"count": 5, "category": "Ancient history"}`. Existing or repeated titles are skipped.
- `POST /api/research/topics/{topic_id}` researches a saved topic and persists the report, claims, source records, and claim-to-source links.
- `GET /api/research/topics/{topic_id}` returns the latest saved research report.

Topic ideas are unverified suggestions. Research claims are classified as established facts, scholarly hypotheses, or legends. A research report is accepted only when each claim cites a URL returned by Gemini's Google Search grounding and at least two trusted institutional/academic sources are present.

Google Search grounding is **off by default** to avoid unexpected search usage or charges. After reviewing [Google's grounding documentation](https://ai.google.dev/gemini-api/docs/google-search) and [current pricing](https://ai.google.dev/gemini-api/docs/pricing), enable it in your local `.env` with `GEMINI_SEARCH_ENABLED=true`, then restart the backend. The application does not make Gemini requests until you call one of the endpoints; tests use mocked responses and do not consume your API quota.

## Phase 3 — Script generation

- `POST /api/scripts/topics/{topic_id}` generates and saves a script from the topic's latest research report.
- `GET /api/scripts/topics/{topic_id}` returns the latest saved script.

Scripts contain a hook, scene-by-scene narration and visual prompts, duration estimates totaling 45–60 seconds, and source-linked research claims. Each script is tied to the research report it used. Gemini output is validated against strict Pydantic schemas; unsupported claim IDs, invalid scene order, mismatched durations, and out-of-range narration length are rejected. Review the narration and claims before production.

## Phase 4 — voice generation

Piper generates one continuous WAV narration from a saved script. Install the project dependencies, listen to [Piper voice samples](https://rhasspy.github.io/piper-samples), and review the [voice catalog](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/VOICES.md), [voice licensing guide](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/LICENSING.md), and [commercial-use list](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/COMMERCIAL_USE.md) before approving a voice. The engine is GPL-3.0-or-later; each voice model has its own licensing and training-data terms. Keep the selected voice's `MODEL_CARD`.

After approving a voice, set `PIPER_VOICE_ID`, `PIPER_MODEL_PATH`, and `PIPER_MODEL_CARD_PATH` in `.env`. Download it with Piper into `storage/voices`, build and start the local Piper HTTP service, then restart the backend:

```powershell
docker compose -f docker-compose.piper.yml build
$voiceId = (Get-Content .env | Where-Object { $_ -match '^PIPER_VOICE_ID=' } | Select-Object -First 1) -replace '^PIPER_VOICE_ID=', ''
if (-not $voiceId) { throw "Set PIPER_VOICE_ID in .env to the voice you approved." }
docker compose -f docker-compose.piper.yml run --rm --entrypoint python piper `
  -m piper_tts.download_voices $voiceId --data-dir /voices
docker compose -f docker-compose.piper.yml up -d
```

The downloader saves the `.onnx` and `.onnx.json` files. Also download and keep that voice's `MODEL_CARD` from its directory in the [Piper voice repository](https://huggingface.co/rhasspy/piper-voices/tree/main), then point `PIPER_MODEL_PATH` and `PIPER_MODEL_CARD_PATH` to those files. Set `PIPER_TTS_URL=http://127.0.0.1:5001` in `.env`. The app uses a local Piper HTTP service because its Python 3.15 environment does not have a compatible `onnxruntime` package; the Piper container uses Python 3.12. Voice configuration is deliberately required; the app does not silently select or download a model.

- `POST /api/scripts/{script_id}/audio` generates audio and returns measured WAV metadata.
- `GET /api/scripts/{script_id}/audio` downloads the latest WAV.
- `GET /api/scripts/{script_id}/audio/metadata` returns the latest audio metadata.

Generated files are stored under the ignored `storage/audio` directory. The API validates the WAV encoding, measures its duration and sample rate, and records the model checksum and voice ID for reproducibility.
