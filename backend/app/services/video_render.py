import math
import shutil
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

from imageio_ffmpeg import get_ffmpeg_exe


WIDTH = 1080
HEIGHT = 1920
FPS = 30


def rendered_video_path(storage_root: Path, script_id: UUID) -> Path:
    return storage_root / "video" / f"{script_id}.mp4"


def ffmpeg_executable() -> str:
    return shutil.which("ffmpeg") or get_ffmpeg_exe()


def render_short(
    images: list[Path],
    scene_weights: list[int],
    audio_path: Path,
    audio_duration: float,
    output_path: Path,
) -> tuple[float, int]:
    total_frames = math.ceil(audio_duration * FPS)
    remaining_frames = total_frames - len(images)
    if remaining_frames < 0:
        raise ValueError("Narration is too short for the number of scenes.")

    weight_total = sum(scene_weights)
    boundary = 0
    cumulative_weight = 0
    command = [
        ffmpeg_executable(),
        "-nostdin", "-hide_banner", "-loglevel", "error",
    ]
    filters = []
    for index, (image, weight) in enumerate(zip(images, scene_weights, strict=True)):
        cumulative_weight += weight
        next_boundary = index + 1 + remaining_frames * cumulative_weight // weight_total
        frames = next_boundary - boundary
        boundary = next_boundary
        command.extend(["-loop", "1", "-framerate", str(FPS), "-i", str(image)])
        filters.append(
            f"[{index}:v]trim=end_frame={frames},setpts=PTS-STARTPTS,"
            f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,"
            f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
            f"format=yuv420p[v{index}]"
        )

    inputs = "".join(f"[v{index}]" for index in range(len(images)))
    filters.append(f"{inputs}concat=n={len(images)}:v=1:a=0[video]")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_name(f".{uuid4()}.mp4")
    command.extend([
        "-i", str(audio_path), "-filter_complex_threads", "1",
        "-filter_complex", ";".join(filters),
        "-map", "[video]", "-map", f"{len(images)}:a:0",
        "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast",
        "-c:a", "aac", "-movflags", "+faststart", str(temporary_path),
    ])
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=300)
        size = temporary_path.stat().st_size
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)

    return total_frames / FPS, size
