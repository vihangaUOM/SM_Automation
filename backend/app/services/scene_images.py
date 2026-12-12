from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from PIL import Image, ImageOps


MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 8_000_000


def scene_image_path(storage_root: Path, scene_id: UUID) -> Path:
    return storage_root / "scene-images" / f"{scene_id}.png"


def save_scene_image(content: bytearray, expected_format: str, path: Path) -> None:
    try:
        with Image.open(BytesIO(content), formats=[expected_format]) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS:
                raise ValueError("Image exceeds 8 megapixels.")
            if getattr(source, "is_animated", False):
                raise ValueError("Upload a still image.")
            image = ImageOps.exif_transpose(source).convert("RGBA")
            image.info.clear()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Image could not be decoded as the declared format.") from exc

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{uuid4()}.png")
    try:
        image.save(temporary_path, format="PNG")
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)
