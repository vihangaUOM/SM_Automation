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

## Visual production planning

`GET /api/scripts/{script_id}/visual-plan` returns a 9:16 storyboard from a
saved script. Each scene includes its visual prompt, narration, and estimated
start and end times in seconds. Use the scene order to prepare matching visual
assets. The timings come from the script estimates and should be aligned to
the actual narration before rendering. This endpoint uses the saved script
and requires no Gemini or Piper call.

Attach a still PNG or JPEG to a scene by sending the image bytes directly to
`PUT /api/scripts/{script_id}/scenes/{scene_order}/image`. The upload limit is
10 MiB and 8 megapixels. A successful upload returns `204` and replaces the
scene's previous image. Images are stored as PNG under
`storage/scene-images`. The storyboard includes an `image_url` for each scene
with an image. Use that URL to retrieve the PNG.

```powershell
curl.exe --fail --request PUT --header "Content-Type: image/png" --data-binary "@scene-1.png" "http://127.0.0.1:8000/api/scripts/<script-id>/scenes/1/image"
```

## Vertical video rendering

After uploading an image for each scene and generating narration for the same
script, call `POST /api/scripts/{script_id}/video` to render a 1080 × 1920,
30 fps MP4 with H.264 video and AAC audio. Scene lengths are proportional to
the storyboard estimates and scaled to the narration duration. Images are
fit inside the frame with black padding as needed.

`GET /api/scripts/{script_id}/video` downloads the last successful render.
Render again after changing an image or regenerating narration. The generated
file is stored under `storage/video`. Rendering uses FFmpeg locally, using
the executable on PATH when available or the executable provided by
`imageio-ffmpeg`. Platforms without a bundled executable need FFmpeg on PATH.

## Upload a private Short to YouTube

Enable YouTube Data API v3 in your Google Cloud project and save a Desktop
OAuth client JSON at `credentials/youtube-client.json`. If the OAuth app is
in Testing, add the account that manages your channel as a test user.
Install the project requirements, render your script, then run from the
repository root:

```powershell
.\venv\Scripts\python.exe -m backend.upload_youtube <script-id> --title "Short title" --description "Short description" --tag "topic keyword" --made-for-kids no
```

Set the audience option for the actual video. Repeat `--tag` for multiple
keyword tags. If omitted, the uploader uses a short description based on
the title and default history tags. The uploader uses the Education category
and sets visibility to Private.

Sign in with the account for the intended channel on the first run.
Authorization is saved in the OS credential store, which is Windows
Credential Manager on Windows. Future runs reuse it. An External OAuth app
in Testing has refresh tokens that expire after seven days. If you need
to switch channels, use `--reauthorize`.

The browser callback directs you back to PowerShell. The terminal reports
whether Google authorization succeeds and when the upload starts. If sign-in
fails before the upload starts, retry using the new browser tab opened by the
command. Share only the terminal error line for troubleshooting.

On success, the command prints the video URL and saves a receipt under
`storage/youtube`. It checks the processing status through the YouTube API
and prints the saved visibility, description, and tags. After YouTube
finishes processing, it sets a custom thumbnail from the first frame.
Use `--thumbnail` to provide your own PNG or JPEG. The channel must be
eligible to set custom thumbnails.

If processing takes longer than the initial wait, run the command with
the same ID and `--finish`. That opens the recorded video and completes the
thumbnail step without uploading another copy. To edit an existing video's
description or tags, pass those options with `--finish`. Google requests
video-edit permission the first time you use it.

```powershell
.\venv\Scripts\python.exe -m backend.upload_youtube <script-id> --finish --description "Updated description" --tag "topic keyword"
```

If the receipt is pending and has no video ID, check YouTube Studio before
retrying. If you confirm the video was never uploaded, move the pending
record aside and run the command again.

## Schedule one public Short per day

Use the continuous EC2 worker below to create and upload a new episode
every day. This calendar is available for a fixed set of finished videos.

The publishing calendar takes a batch of finished videos and sends it to
YouTube in one session. YouTube makes each video public on its scheduled
day. The first date is the local publication date. The calendar uses
`DAILY_RUN_TIME` and `DAILY_TIMEZONE`, which default to 09:00 in Sri Lanka.

Review the rendered MP4s and their title, description, tags and audience.
Save the list in publication order in `storage/youtube-calendar.json`.
Use the channel ID from the channel's advanced YouTube account settings.

```json
{
  "channel_id": "UC0000000000000000000000",
  "first_date": "2027-01-01",
  "episodes": [
    {
      "script_id": "00000000-0000-0000-0000-000000000000",
      "title": "An example title",
      "description": "The reviewed description, sources and visual credits.",
      "tags": ["ancient history", "archaeology"],
      "made_for_kids": false
    }
  ]
}
```

The command reads each file from `storage/video/<script-id>.mp4`.
For videos rendered on EC2, download the MP4s from the dashboard into
that directory. Preview the calendar, then submit the approved batch.

```powershell
.\venv\Scripts\python.exe -m backend.publish_youtube storage/youtube-calendar.json
.\venv\Scripts\python.exe -m backend.publish_youtube storage/youtube-calendar.json --upload-and-schedule
```

The first submission requests YouTube edit permission if needed and verifies
the signed-in channel. The uploader sends each video as private, sets its
thumbnail, and records its confirmed public release time under `storage/youtube`.
If processing is still pending, run the same submission again. It resumes a
recorded upload using its video ID. Check YouTube Studio if a receipt has no
video ID. You can review and change confirmed times in YouTube Studio after
the batch is submitted.

The calendar schedules finished videos. The EC2 production queue tracks
the earlier stages of preparing each episode and rendering it for review.

## Run continuous daily production on EC2

The worker uses the daily time and timezone to select a fresh object from
The Metropolitan Museum of Art's Open Access collection. It builds a script
from the museum's catalog, creates scene cards from its public-domain
photograph, generates narration with Piper, and renders a Short. It continues
one episode at a time until paused. Existing queued topics take priority.
[The Met's Open Access image policy](https://www.metmuseum.org/policies/image-resources)

### Enable automatic production

Set `DAILY_CREATE_TOPICS=true` in the private `.env.ec2` file.
This mode uses the museum's public catalog and local rendering.
The default schedule is 09:00 in Sri Lanka.

```dotenv
DAILY_CREATE_TOPICS=true
```

With automatic YouTube uploads paused, the worker renders and saves a
Short for review.

### Enable automatic YouTube uploads

For a single channel you own, create a Personal mode project in Google Auth
Platform using the Google account that manages the channel. Select **Desktop
app**, download the OAuth client JSON to `credentials/youtube-personal-client.json`,
and enable YouTube Data API v3 in the new project. Personal mode skips app branding
verification and the seven-day Testing token expiration.
[Google Personal mode setup](https://support.google.com/cloud/answer/15544987?hl=en)

Authorize the channel once on your PC.

```powershell
.\venv\Scripts\python.exe -m backend.auto_upload_youtube credentials/youtube.json --client-file credentials/youtube-personal-client.json
```

If using an existing External client, set its publishing status to **In
production** before issuing the EC2 credential. The command defaults to
`credentials/youtube-client.json` when `--client-file` is omitted.

Transfer this file privately over SSH and install it as
`~/sm-automation/credentials/youtube.json` on EC2. Give container user
`10001` read access and restrict access to the file. The worker mounts
`credentials` read-only.

Set `DAILY_YOUTUBE_CHANNEL_ID` to the channel ID. Set
`DAILY_YOUTUBE_MADE_FOR_KIDS` according to the intended channel audience.
Set `DAILY_YOUTUBE_PUBLIC=true` to authorize the worker to upload and
schedule one Short per daily run on that channel. This applies to both
automatically created episodes and topics added to the daily queue. The
worker adds a description with source links, tags and a thumbnail, and
confirms the channel before uploading. For a custom description or visual
credits, save the text in `storage/upload-descriptions/<script-id>.txt`
on the shared media volume.

The worker uploads each finished Short as private and schedules it to go
public one hour after YouTube accepts the upload. If processing takes
longer than an hour, it goes public when the worker completes processing
and thumbnail setup. You can edit it in YouTube Studio while it is private.
Pause new uploads by setting `DAILY_YOUTUBE_PUBLIC=false`. Manage videos
already scheduled through YouTube Studio.

Apply the settings from the EC2 project directory.

```bash
sudo docker compose --env-file .env.ec2 -f compose.ec2.yml up -d --no-build
sudo docker compose --env-file .env.ec2 -f compose.ec2.yml exec daily python -m backend.daily_workflow status
```

## Phase 9 · Run a production workflow

Start the current backend with `uvicorn backend.app.main:app` and make sure
PostgreSQL and Piper are available. Run the following from the project root
with the ID of a saved topic:

```powershell
.\venv\Scripts\python.exe -m backend.run_workflow <topic-id>
```

The job reuses saved research, a saved script, and narration when available.
When a stage needs new research or a script, it calls the configured Gemini
service. Each run records its current stage, failure details, and output IDs
under `storage/workflows`. Run the same command to continue after resolving
an error.

If the job needs visuals, it prints the missing scene prompts. Prepare one
image per missing scene, named `scene-1.png`, `scene-2.jpg`, and so on,
then run the job with the image folder:

```powershell
.\venv\Scripts\python.exe -m backend.run_workflow <topic-id> --images-dir ".\my-scene-images"
```

When the job reaches `ready_for_review`, check the MP4 it prints. If you
approve it, use that script ID with the private YouTube upload command.
Later runs reuse the render while the narration, scene images, and MP4
match the saved run record.

## Phase 10 · Daily workflow on AWS EC2

The daily worker runs at most one queued topic per calendar day in the
configured timezone. The default is 09:00 Asia/Colombo. It uses the same
workflow as Phase 9 and saves queue status and run history on the host.
Queued topics upload automatically when public publishing is enabled.
With publishing paused, the daily workflow saves the render for review.

### Set up the EC2 host

1. Launch an on-demand Linux EC2 instance with EBS storage and outbound
   internet access. The Compose setup runs on a single x86-64 Linux host,
   such as Amazon Linux 2023 or Ubuntu. Check instance, EBS, and network costs in your selected
   region. Allow SSH from your IP in the instance security group.
   The API is reached through an SSH tunnel.
   [EC2 launch guide](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/EC2_GetStarted.html)
2. Install Docker Engine with the Compose plugin and enable the Docker
   service at boot. Transfer this version of the project source to the
   instance. [Amazon Linux Docker setup](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-docker.html)
   · [Docker Engine setup for Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
   · [Compose plugin setup](https://docs.docker.com/compose/install/linux/)
3. In the project folder on EC2, create a private deployment environment
   file. Use two distinct values from `openssl rand -hex 32` for the
   PostgreSQL passwords. Set the Gemini key and enable search grounding
   if this deployment will generate research automatically.

   ```bash
   if [ ! -e .env.ec2 ]; then install -m 600 .env.ec2.example .env.ec2; fi
   mkdir -p storage/voices
   ```

   Copy the approved voice's `.onnx`, `.onnx.json`, and `.MODEL_CARD` files
   into `storage/voices` on the instance. Set `DAILY_RUN_TIME` in the environment
   file to the desired local time.
4. Start the stack and inspect the worker log.

   ```bash
   sudo docker compose --env-file .env.ec2 -f compose.ec2.yml up -d --build
   sudo docker compose --env-file .env.ec2 -f compose.ec2.yml ps
   sudo docker compose --env-file .env.ec2 -f compose.ec2.yml logs --tail 30 daily
   ```

   If Compose reports that it needs a newer Buildx version, build the images
   directly with Docker. These commands use `sm-automation` as the Compose
   project name.

   ```bash
   sudo docker build -t history-shorts-backend:ec2 .
   sudo docker build -t sm-automation-piper -f Dockerfile.piper .
   sudo docker compose -p sm-automation --env-file .env.ec2 -f compose.ec2.yml up -d --no-build --wait
   ```

The EC2 stack uses its own PostgreSQL and media volumes. A fresh deployment
starts with an empty topic list. Both volumes persist across container updates.
Back up PostgreSQL and the media volume before replacing the instance.
[EBS volume lifetime](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/preserving-volumes-on-termination.html)

### Add topics and review runs

From your PC, open an SSH tunnel to the instance:

```powershell
ssh -L 8001:127.0.0.1:8000 ec2-user@EC2_HOST
```

Amazon Linux uses `ec2-user`. Use `ubuntu` for an Ubuntu instance.

Open <http://127.0.0.1:8001/docs> and save a topic using `POST /api/topics/`.
Use its ID in the queue command on EC2:

```bash
topic_id="PASTE_THE_HOSTED_TOPIC_ID"
sudo docker compose --env-file .env.ec2 -f compose.ec2.yml exec daily python -m backend.daily_workflow enqueue "$topic_id"
sudo docker compose --env-file .env.ec2 -f compose.ec2.yml exec daily python -m backend.daily_workflow status
```

At or after the scheduled time, the worker takes the oldest queued topic.
If the queue is empty, a topic added later that day can take the day's slot.
If a run needs images, attach them using the visual endpoints in Swagger
and enqueue the same topic again. Use `GET /api/scripts/topics/{topic_id}`
to find its script ID. The worker can also read
`/app/storage/incoming/<topic-id>/scene-1.png` and corresponding files from
the shared media volume. A failed run can be queued again after its error
is resolved. The worker prints the script ID when the MP4 is ready for
review. Download it from `GET /api/scripts/{script_id}/video` through
the tunnel. To use the existing uploader on your PC, save that MP4 as
`storage/video/<script-id>.mp4` in your local project. Use the same script
ID with the local private upload command.

### Production dashboard

Open <http://127.0.0.1:8001/dashboard> through the EC2 SSH tunnel, or
<http://127.0.0.1:8000/dashboard> when running FastAPI locally. Select a
saved topic to see its progress from research through YouTube upload.
The dashboard refreshes automatically and counts down to the next
production slot in the scheduler's timezone. FastAPI serves the dashboard
and its assets.

With local PostgreSQL running, start the development dashboard from the
project folder in PowerShell.

```powershell
.\venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

The **Failure handling** panel shows failed topics, missing scene images,
automatic topic-selection errors, and a daily worker that has stopped
sending heartbeats. It shows the last recorded failure detail. After
resolving the cause for an existing job, click **Queue retry** to return
it to the queue for the next available daily slot.

The YouTube stage reads receipts in the deployment's `storage/youtube`
directory. When uploading from your PC, copy the receipt for that script
ID to the same directory on the EC2 media volume to update its status.
