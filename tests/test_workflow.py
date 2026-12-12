from collections import Counter
from pathlib import Path
from uuid import uuid4

import httpx

from backend import run_workflow as workflow


def test_workflow_resumes_and_renders_only_when_inputs_change(tmp_path):
    topic, report, script, audio = (uuid4() for _ in range(4))
    topic_path = f"/api/topics/{topic}"
    research_path = f"/api/research/topics/{topic}"
    latest_script_path = f"/api/scripts/topics/{topic}"
    script_path = f"/api/scripts/{script}"
    scene_path = f"{script_path}/scenes/1/image"
    calls = Counter()
    image_etag = None
    video_etag = None

    def handle(request):
        nonlocal image_etag, video_etag
        path = request.url.path
        calls[request.method, path] += 1
        if path == "/openapi.json":
            return httpx.Response(200, json={"paths": {
                "/api/scripts/{script_id}/video": {},
                "/api/scripts/{script_id}/visual-plan": {},
            }})
        if path == topic_path:
            return httpx.Response(200, json={"id": str(topic)})
        if path == research_path:
            return httpx.Response(201, json={"id": str(report)}) if request.method == "POST" else httpx.Response(404)
        if path == latest_script_path:
            if request.method == "GET":
                return httpx.Response(404)
            return httpx.Response(201, json={"id": str(script), "research_report_id": str(report)})
        if path == f"{script_path}/audio":
            if request.method == "POST":
                return httpx.Response(201, json={"id": str(audio)})
            if not calls["POST", path]:
                return httpx.Response(404)
            return httpx.Response(206, headers={"ETag": '"audio"'})
        if path == f"{script_path}/audio/metadata":
            return httpx.Response(200, json={"id": str(audio)})
        if path == f"{script_path}/visual-plan":
            return httpx.Response(200, json={"scenes": [
                {"scene_order": 1, "visual_prompt": "Ship in the Atlantic", "image_url": scene_path if image_etag else None},
            ]})
        if path == scene_path:
            if request.method == "PUT":
                assert request.headers["content-type"] == "image/png"
                image_etag = '"image-1"'
                return httpx.Response(204)
            return httpx.Response(206, headers={"ETag": image_etag})
        if path == f"{script_path}/video":
            if request.method == "POST":
                video_etag = f'"video-{calls["POST", path]}"'
                return httpx.Response(201, json={"audio_id": str(audio), "duration_seconds": 48})
            return httpx.Response(206, headers={"ETag": video_etag}) if video_etag else httpx.Response(404)
        raise AssertionError(f"Unexpected request: {request.method} {path}")

    checkpoint = tmp_path / "workflow.json"
    with httpx.Client(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handle)) as client:
        workflow._run(client, checkpoint, workflow.WorkflowRun(topic_id=topic), None)
        state = workflow.WorkflowRun.model_validate_json(checkpoint.read_text(encoding="utf-8"))
        assert state.status == "needs_images" and state.missing_scene_orders == [1]
        (tmp_path / "scene-1.png").write_bytes(b"image fixture")

        workflow._run(client, checkpoint, state, tmp_path)
        state = workflow.WorkflowRun.model_validate_json(checkpoint.read_text(encoding="utf-8"))
        assert state.status == "ready_for_review"
        workflow._run(client, checkpoint, state, tmp_path)
        assert calls["POST", f"{script_path}/video"] == 1
        image_etag = '"image-2"'
        workflow._run(client, checkpoint, state, tmp_path)

    assert calls["POST", f"{script_path}/video"] == 2
    assert calls["POST", latest_script_path] == 1
    assert calls["POST", research_path] == 1
    assert calls["POST", f"{script_path}/audio"] == 1


def test_failed_job_leaves_a_retryable_checkpoint(monkeypatch, tmp_path):
    topic = uuid4()
    monkeypatch.setattr(workflow.settings, "storage_path", tmp_path)
    monkeypatch.setattr(workflow.sys, "argv", ["run_workflow", str(topic)])

    def fail_research(client: httpx.Client, path: Path, run, images_dir):
        workflow._checkpoint(path, run, "research")
        raise workflow.WorkflowError("Gemini API returned HTTP 429.")

    monkeypatch.setattr(workflow, "_run", fail_research)
    assert workflow.main() == 1
    record = tmp_path / "workflows" / f"{topic}.json"
    state = workflow.WorkflowRun.model_validate_json(record.read_text(encoding="utf-8"))
    assert state.stage == "research" and state.status == "failed"
    assert state.error == "Gemini API returned HTTP 429."
