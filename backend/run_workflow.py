import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx
from filelock import FileLock, Timeout
from pydantic import BaseModel, Field, ValidationError

from backend.app.config import settings
from backend.app.services.scene_images import MAX_IMAGE_BYTES
from backend.app.services.video_render import rendered_video_path


RunStatus = Literal["running", "failed", "needs_images", "ready_for_review"]


class WorkflowError(RuntimeError):
    pass


class WorkflowRun(BaseModel):
    topic_id: UUID
    stage: str = "backend"
    status: RunStatus = "running"
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    error: str | None = None
    research_id: UUID | None = None
    script_id: UUID | None = None
    audio_id: UUID | None = None
    missing_scene_orders: list[int] = Field(default_factory=list)
    render_inputs: dict[str, str] = Field(default_factory=dict)
    video_etag: str | None = None


def _checkpoint(
    path: Path, run: WorkflowRun, stage: str, status: RunStatus = "running", error: str | None = None,
) -> None:
    run.stage = stage
    run.status = status
    run.error = error
    run.updated_at = datetime.now(timezone.utc)
    temporary = path.with_name(f".{uuid4()}.json")
    try:
        temporary.write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _check_response(response: httpx.Response, permitted: tuple[int, ...] = ()) -> None:
    if response.is_success or response.status_code in permitted:
        return
    response.read()
    try:
        detail = response.json().get("detail")
    except (AttributeError, ValueError):
        detail = None
    message = f"{response.request.method} {response.request.url.path} returned HTTP {response.status_code}."
    if detail:
        message = f"{message} {detail}"
    raise WorkflowError(message)


def _request(
    client: httpx.Client, method: str, path: str, permitted: tuple[int, ...] = (), **kwargs,
) -> httpx.Response:
    response = client.request(method, path, **kwargs)
    _check_response(response, permitted)
    return response


def _download_etag(client: httpx.Client, path: str) -> str | None:
    with client.stream("GET", path, headers={"Range": "bytes=0-0"}) as response:
        _check_response(response, (404, 410))
        if response.status_code in {404, 410}:
            return None
        etag = response.headers.get("etag")
        if not etag:
            raise WorkflowError(f"The backend did not provide a file version for {path}.")
        return etag


def _attach_scene_image(client: httpx.Client, script_path: str, order: int, folder: Path) -> bool:
    formats = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    matches = [folder / f"scene-{order}{ext}" for ext in formats]
    present = [path for path in matches if path.is_file()]
    if not present:
        return False
    if len(present) > 1:
        raise WorkflowError(f"Choose one image for scene {order} in {folder}.")
    image = present[0]
    with image.open("rb") as file:
        content = file.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise WorkflowError(f"Scene image exceeds 10 MiB: {image}")
    _request(
        client, "PUT", f"{script_path}/scenes/{order}/image",
        content=content, headers={"Content-Type": formats[image.suffix]},
    )
    return True


def _render_inputs(client: httpx.Client, script_path: str, scene_orders: list[int]) -> dict[str, str]:
    audio_id = _request(client, "GET", f"{script_path}/audio/metadata").json()["id"]
    audio_etag = _download_etag(client, f"{script_path}/audio")
    if audio_etag is None:
        raise WorkflowError("The narration file disappeared. Run the job again to restore it.")
    inputs = {"audio_id": audio_id, "audio_etag": audio_etag}
    for order in scene_orders:
        image_etag = _download_etag(client, f"{script_path}/scenes/{order}/image")
        if image_etag is None:
            raise WorkflowError(f"Scene {order} image disappeared. Run the job again after replacing it.")
        inputs[f"scene-{order}"] = image_etag
    return inputs


def _run(
    client: httpx.Client, path: Path, run: WorkflowRun, images_dir: Path | None,
) -> None:
    _checkpoint(path, run, "backend")
    routes = _request(client, "GET", "/openapi.json").json()["paths"]
    if "/api/scripts/{script_id}/video" not in routes or "/api/scripts/{script_id}/visual-plan" not in routes:
        raise WorkflowError("Restart the backend using the current project code to load the video and visual routes.")
    _request(client, "GET", f"/api/topics/{run.topic_id}")

    if run.script_id is None:
        _checkpoint(path, run, "script")
        script_path = f"/api/scripts/topics/{run.topic_id}"
        script = _request(client, "GET", script_path, (404,))
        if script.status_code == 404:
            _checkpoint(path, run, "research")
            research_path = f"/api/research/topics/{run.topic_id}"
            research = _request(client, "GET", research_path, (404,))
            if research.status_code == 404:
                print("Researching the topic.", flush=True)
                research = _request(client, "POST", research_path)
            run.research_id = UUID(research.json()["id"])
            _checkpoint(path, run, "script")
            print("Generating the script.", flush=True)
            script = _request(client, "POST", script_path)
        script_data = script.json()
        run.script_id = UUID(script_data["id"])
        run.research_id = UUID(script_data["research_report_id"])

    _checkpoint(path, run, "narration")
    script_path = f"/api/scripts/{run.script_id}"
    if _download_etag(client, f"{script_path}/audio") is None:
        print("Generating narration.", flush=True)
        audio = _request(client, "POST", f"{script_path}/audio")
    else:
        audio = _request(client, "GET", f"{script_path}/audio/metadata")
    run.audio_id = UUID(audio.json()["id"])

    _checkpoint(path, run, "visuals")
    plan = _request(client, "GET", f"{script_path}/visual-plan").json()
    scenes = plan["scenes"]
    if not scenes:
        raise WorkflowError("The selected script has no scenes.")
    missing = []
    for scene in scenes:
        order = scene["scene_order"]
        if scene["image_url"] or (
            images_dir is not None and _attach_scene_image(client, script_path, order, images_dir)
        ):
            continue
        missing.append(order)
        print(f"Scene {order}: {scene['visual_prompt']}")
    run.missing_scene_orders = missing
    if missing:
        _checkpoint(path, run, "visuals", "needs_images")
        print("Add the missing images as scene-<number>.png or .jpg, then rerun with --images-dir.")
        return

    _checkpoint(path, run, "render")
    scene_orders = [scene["scene_order"] for scene in scenes]
    inputs = _render_inputs(client, script_path, scene_orders)
    video_path = f"{script_path}/video"
    video_etag = _download_etag(client, video_path)
    if inputs != run.render_inputs or not video_etag or video_etag != run.video_etag:
        # Clear the previous match before a request that might replace the MP4.
        run.video_etag = None
        run.render_inputs = {}
        _checkpoint(path, run, "render")
        print("Rendering the MP4.", flush=True)
        video = _request(client, "POST", video_path).json()
        if video["audio_id"] != inputs["audio_id"] or _render_inputs(client, script_path, scene_orders) != inputs:
            raise WorkflowError("The scene images or narration changed during rendering. Run the job again.")
        video_etag = _download_etag(client, video_path)
        if not video_etag:
            raise WorkflowError("The backend rendered the video but the download is unavailable.")
        run.render_inputs = inputs
        run.video_etag = video_etag
        print(f"Rendered {video['duration_seconds']:.2f} seconds.")
    else:
        print("Reused the rendered MP4.")

    run.audio_id = UUID(inputs["audio_id"])
    _checkpoint(path, run, "review", "ready_for_review")
    output = rendered_video_path(settings.storage_path.resolve(), run.script_id)
    print(f"Ready for review: {output if output.is_file() else client.base_url.join(video_path)}")
    print(f"Script ID for private upload after review: {run.script_id}")


def run_topic(
    topic_id: UUID,
    api_url: str | httpx.URL = "http://127.0.0.1:8000",
    images_dir: Path | None = None,
) -> WorkflowRun:
    folder = settings.storage_path.resolve() / "workflows"
    path = folder / f"{topic_id}.json"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with FileLock(str(path.with_suffix(".lock")), timeout=0):
            run = (
                WorkflowRun.model_validate_json(path.read_text(encoding="utf-8"))
                if path.is_file() else WorkflowRun(topic_id=topic_id)
            )
            try:
                with httpx.Client(base_url=api_url, timeout=360, trust_env=False) as client:
                    _run(client, path, run, images_dir)
            except (WorkflowError, httpx.RequestError, OSError, ValueError, KeyError) as exc:
                error = str(exc) or type(exc).__name__
                _checkpoint(path, run, run.stage, "failed", error)
            except KeyboardInterrupt:
                _checkpoint(path, run, run.stage, "failed", "Interrupted")
                raise
    except Timeout as exc:
        raise WorkflowError("This topic already has a workflow in progress.") from exc
    except (OSError, ValidationError) as exc:
        raise WorkflowError(
            f"Could not load or save the workflow record ({type(exc).__name__}): {path}"
        ) from exc
    if run.status == "failed":
        print(f"Workflow stopped at {run.stage}. {run.error}", file=sys.stderr)
    print(f"Run record: {path}", flush=True)
    return run


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Shorts production job up to video review.")
    parser.add_argument("topic_id", type=UUID)
    parser.add_argument("--images-dir", type=Path, help="Folder with scene-1.png, scene-2.jpg, and so on.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    if args.images_dir is not None and not args.images_dir.is_dir():
        parser.error("--images-dir must point to an existing directory")
    try:
        url = httpx.URL(args.api_url)
    except httpx.InvalidURL:
        parser.error("--api-url must point to the local backend")
    if url.scheme != "http" or url.host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("--api-url must point to the local backend")

    try:
        run = run_topic(args.topic_id, url, args.images_dir)
    except WorkflowError as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return int(run.status == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
