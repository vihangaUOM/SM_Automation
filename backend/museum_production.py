"""Produce an episode using public-domain objects in The Met's Open Access API."""

from collections.abc import Iterator
from datetime import date
from io import BytesIO
from pathlib import Path
from random import Random
from uuid import UUID, uuid4

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.database.session import SessionLocal
from backend.app.models import GeneratedScript, GeneratedScriptScene, ResearchClaim, ResearchReport, ResearchSource, Topic
from backend.app.schemas.script import ScriptDraft, ScriptSceneDraft
from backend.app.services.scene_images import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, save_scene_image, scene_image_path
from backend.app.services.script_validation import validate_script_sources
from backend.app.services.topic_utils import normalize_topic_title
from backend.run_workflow import WorkflowError


COLLECTION_API = "https://collectionapi.metmuseum.org/public/collection"
MUSEUM = "The Metropolitan Museum of Art"
TOPICS = (
    "ancient Egyptian amulet", "Roman glass", "Aztec sculpture", "Japanese woodblock",
    "medieval manuscript", "Islamic ceramic", "African bronze", "silk textile",
    "bronze mirror", "navigation instrument", "Greek pottery", "ancient coin",
    "Chinese porcelain", "Andean textile", "Mughal painting", "European clock",
)


class MuseumObject(BaseModel):
    objectID: int
    title: str = Field(min_length=3, max_length=100)
    objectDate: str = Field(min_length=1, max_length=76)
    objectName: str = Field(min_length=1)
    department: str
    medium: str = Field(min_length=1, max_length=140)
    primaryImageSmall: str
    isPublicDomain: bool
    culture: str = ""

    @property
    def source_url(self) -> str:
        return f"https://www.metmuseum.org/art/collection/search/{self.objectID}"


def _collection_objects(client: httpx.Client, day: date) -> Iterator[MuseumObject]:
    seed = day.toordinal()
    random = Random(seed)
    params = {"q": TOPICS[seed % len(TOPICS)], "hasImages": "true", "limit": 24}
    initial = client.get("/v1.1/search", params=params).raise_for_status().json()
    page_count = max(1, (min(initial.get("total", 0), 9984) + 23) // 24)
    page = seed // len(TOPICS) % page_count
    pages = [initial]
    if page:
        rotated = client.get("/v1.1/search", params={**params, "offset": page * 24})
        pages.insert(0, rotated.raise_for_status().json())
    for page_data in pages:
        ids = page_data.get("objectIDs") or []
        random.shuffle(ids)
        for object_id in ids[:8]:
            if not isinstance(object_id, int):
                continue
            result = client.get(f"/v1/objects/{object_id}")
            if result.status_code in {404, 410}:
                continue
            result.raise_for_status()
            try:
                item = MuseumObject.model_validate(result.json())
            except ValidationError:
                continue
            if item.isPublicDomain and item.objectID == object_id and item.department != "The Libraries":
                yield item


def _object_image(client: httpx.Client, item: MuseumObject) -> Image.Image | None:
    url = httpx.URL(item.primaryImageSmall)
    if url.scheme != "https" or url.host != "images.metmuseum.org" or url.userinfo or url.port:
        return None
    content = bytearray()
    try:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > MAX_IMAGE_BYTES:
                    return None
        with Image.open(BytesIO(content), formats=["JPEG", "PNG"]) as image:
            if image.width * image.height <= MAX_IMAGE_PIXELS:
                return ImageOps.exif_transpose(image).convert("RGB")
    except (httpx.HTTPStatusError, OSError, Image.DecompressionBombError):
        return None
    return None


def _write_wrapped(draw, text, font, y, width, limit, fill) -> None:
    words = text.split()
    rows = []
    row = ""
    for word in words:
        candidate = f"{row} {word}".strip()
        if row and draw.textlength(candidate, font=font) > width:
            rows.append(row)
            row = word
        else:
            row = candidate
    rows.append(row)
    if len(rows) > limit:
        rows = rows[:limit]
        rows[-1] = rows[-1].rstrip(".,") + "…"
    for row in rows:
        while row and draw.textlength(row, font=font) > width:
            row = row[:-1]
        draw.text((54, y), row, fill=fill, font=font)
        y += font.size + 9


def _scene_card(photo: Image.Image, label: str, title: str, item: MuseumObject, scene: int) -> bytes:
    background, accent = (
        ("#122224", "#edc68a"), ("#272519", "#e7cba9"), ("#1d2434", "#e8bd93"),
    )[item.objectID % 3]
    canvas = Image.new("RGB", (720, 1280), background)
    draw = ImageDraw.Draw(canvas)
    draw.line((54, 100, 666, 100), fill=accent, width=2)
    draw.text((54, 129), label.upper(), font=ImageFont.load_default(27), fill=accent)
    _write_wrapped(draw, title, ImageFont.load_default(49), 182, 610, 3, "#fff6e5")

    if scene == 3:
        display = ImageOps.fit(photo, (612, 555), method=Image.Resampling.LANCZOS)
    else:
        display = ImageOps.contain(photo, (612, 555), method=Image.Resampling.LANCZOS)
    draw.rectangle((54, 395, 665, 951), fill="#111617", outline=accent, width=2)
    canvas.paste(display, ((720 - display.width) // 2, 395 + (555 - display.height) // 2))
    draw.line((54, 997, 666, 997), fill=accent, width=2)
    _write_wrapped(draw, item.title, ImageFont.load_default(22), 1023, 610, 2, "#fff6e5")
    draw.text((54, 1105), "The Metropolitan Museum of Art · Open Access", font=ImageFont.load_default(22), fill=accent)
    buffer = BytesIO()
    canvas.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def _save_episode(storage: Path, item: MuseumObject, photo: Image.Image, db: Session) -> UUID:
    topic_id, script_id = uuid4(), uuid4()
    topic_title = f"{item.title} ({item.objectDate})"
    title = item.title[:100].strip()
    hook = (
        "What can a single museum object tell us about the past?",
        f"The Met has a {item.objectName.split(',')[0].lower()} with a story in its materials.",
        "A photograph can tell us where to look. A museum label can tell us why.",
    )[item.objectID % 3]
    maker = f" The museum lists its culture as {item.culture}." if 0 < len(item.culture) <= 75 else ""
    scenes = [
        ("The object", item.title, hook + f" The Met catalogues this piece as {item.title}. Look at its silhouette before we read the label."),
        ("When it was made", item.objectDate, f"The museum dates it to {item.objectDate}.{maker} That date puts the object in a specific part of history."),
        ("What it is made of", item.medium, f"The catalogue records the material as {item.medium}. Look closely at the surface and edges as we move in for a closer view."),
        ("Where to find it", "The Met collection", "The Metropolitan Museum of Art keeps the object in its collection. Its public record gives us a way to check the date and materials for ourselves."),
    ]
    source = ResearchSource(title=item.title, url=item.source_url, publisher=MUSEUM)
    statements = [
        f"The Met catalogues the work under the title {item.title}.",
        f"The Met assigns the date {item.objectDate} to this work.{maker}",
        f"The Met records the medium as {item.medium}.",
        "The object is in the collection of The Metropolitan Museum of Art.",
    ]
    claims = [
        ResearchClaim(id=uuid4(), statement=text, classification="established_fact", sources=[source])
        for text in statements
    ]
    topic = Topic(
        id=topic_id, title=topic_title, normalized_title=normalize_topic_title(topic_title),
        category="History through museum objects", research_status="researched",
    )
    report = ResearchReport(topic=topic, summary=" ".join(statements), sources=[source], claims=claims)
    draft = ScriptDraft(
        title=title, hook=hook, hook_claim_ids=[claims[0].id], estimated_duration_seconds=52,
        scenes=[
            ScriptSceneDraft(
                scene_order=index, narration=narration, estimated_duration_seconds=13,
                visual_prompt=f"{label} illustrated with a public-domain photograph of {item.title}.",
                claim_ids=[claim.id],
            )
            for index, ((label, _, narration), claim) in enumerate(zip(scenes, claims, strict=True), 1)
        ],
    )
    validate_script_sources(draft, report)
    db.add(report)
    db.flush()
    script = GeneratedScript(
        id=script_id, topic_id=topic_id, research_report_id=report.id,
        title=draft.title, hook=draft.hook, estimated_duration_seconds=draft.estimated_duration_seconds,
        hook_claims=[claims[0]], scenes=[
            GeneratedScriptScene(
                id=uuid4(), **scene.model_dump(exclude={"claim_ids"}), claims=[claim],
            )
            for scene, claim in zip(draft.scenes, claims, strict=True)
        ],
    )
    db.add(script)
    paths = []
    try:
        for scene, (label, heading, _) in zip(script.scenes, scenes, strict=True):
            path = scene_image_path(storage, scene.id)
            paths.append(path)
            save_scene_image(_scene_card(photo, label, heading, item, scene.scene_order), "PNG", path)
        db.commit()
    except Exception:
        for path in paths:
            path.unlink(missing_ok=True)
        raise
    return topic_id


def create_museum_episode(storage: Path, day: date) -> UUID:
    with SessionLocal() as db, httpx.Client(
        base_url=COLLECTION_API,
        headers={"User-Agent": "HistoryShorts/1.0 (public-domain museum collection features)"},
        timeout=10,
    ) as client:
        for item in _collection_objects(client, day):
            topic_title = normalize_topic_title(f"{item.title} ({item.objectDate})")
            if db.scalar(select(ResearchSource.id).where(ResearchSource.url == item.source_url).limit(1)):
                continue
            if db.scalar(select(Topic.id).where(Topic.normalized_title == topic_title)):
                continue
            image = _object_image(client, item)
            if image is not None:
                return _save_episode(storage, item, image, db)
    raise WorkflowError("No new museum object with a usable public-domain image was found today.")
