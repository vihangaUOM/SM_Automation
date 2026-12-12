from pathlib import Path
from uuid import UUID

import httpx

from backend.auto_upload_youtube import automatic_episode, upload_and_schedule
from backend.run_workflow import WorkflowError, _request


API_URL = "http://127.0.0.1:8000"


def upload_episode(storage: Path, topic_id: UUID, script_id: UUID, *, museum_visuals: bool) -> None:
    with httpx.Client(base_url=API_URL, timeout=30, trust_env=False) as client:
        script = _request(client, "GET", f"/api/scripts/topics/{topic_id}").json()
        report = _request(client, "GET", f"/api/research/topics/{topic_id}").json()
    if script["id"] != str(script_id) or script["research_report_id"] != report["id"]:
        raise WorkflowError("The script or research changed after rendering.")
    description_path = storage / "upload-descriptions" / f"{script_id}.txt"
    try:
        description = description_path.read_text(encoding="utf-8-sig").strip() if description_path.is_file() else None
    except OSError as exc:
        raise WorkflowError("Could not read the saved upload description.") from exc
    episode = automatic_episode(
        script_id, script, report, museum_visuals=museum_visuals, description=description,
    )
    upload_and_schedule(storage, episode)
