from datetime import date
from io import BytesIO

import httpx
import pytest
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend import museum_production as museum
from backend.app.database.base import Base
from backend.app.models import GeneratedScript, ResearchSource
from backend.run_workflow import WorkflowError


def test_museum_episode_uses_a_new_public_domain_object_and_portrait_cards(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(museum, "SessionLocal", sessions)
    jpeg = BytesIO()
    Image.new("RGB", (350, 290), "#306464").save(jpeg, "JPEG")
    fetched_images = []

    def handle(request):
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"objectIDs": [100, 101], "total": 2})
        if "/objects/" in request.url.path:
            object_id = int(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(200, json={
                "objectID": object_id, "title": "Bronze mirror", "objectDate": "100 BCE",
                "objectName": "Mirror", "department": "Greek and Roman Art", "medium": "Bronze",
                "primaryImageSmall": f"https://images.metmuseum.org/example-{object_id}.jpg",
                "isPublicDomain": object_id == 101,
            })
        fetched_images.append(str(request.url))
        return httpx.Response(200, content=jpeg.getvalue())

    client_class = httpx.Client
    monkeypatch.setattr(
        museum.httpx, "Client", lambda **kwargs: client_class(transport=httpx.MockTransport(handle), **kwargs),
    )
    day = date(2026, 12, 13)
    topic_id = museum.create_museum_episode(tmp_path, day)
    with sessions() as db:
        script = db.scalar(select(GeneratedScript).where(GeneratedScript.topic_id == topic_id))
        source = db.scalar(select(ResearchSource))
        assert source.url == "https://www.metmuseum.org/art/collection/search/101"
        assert len(script.scenes) == 4 and script.estimated_duration_seconds == 52
        for scene in script.scenes:
            with Image.open(museum.scene_image_path(tmp_path, scene.id)) as image:
                assert image.format == "PNG" and image.size == (720, 1280)
                image.verify()
    with pytest.raises(WorkflowError, match="No new museum object"):
        museum.create_museum_episode(tmp_path, day)
    assert fetched_images == ["https://images.metmuseum.org/example-101.jpg"]
