"""Assemble short local clips into a single editor source."""
import json
import math
import subprocess
from pathlib import Path

MAX_JOIN_SECONDS = 90
MAX_JOIN_FILES = 5
MAX_JOIN_BYTES = 150 * 1024 * 1024


def _probe(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams",
                             "-show_format", "-of", "json", str(path)],
                            check=True, capture_output=True, timeout=15)
    data = json.loads(result.stdout)
    video = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    duration = float(data["format"]["duration"])
    if not video or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Um arquivo não contém vídeo válido.")
    return video, duration, any(s.get("codec_type") == "audio" for s in data["streams"])


def join_videos(paths, output):
    """Normalize clips in order without stretching, then concatenate."""
    if not 2 <= len(paths) <= MAX_JOIN_FILES:
        raise ValueError("Selecione de 2 a 5 vídeos.")
    infos = [_probe(path) for path in paths]
    if sum(info[1] for info in infos) > MAX_JOIN_SECONDS + 0.01:
        raise ValueError("A duração total deve ser de até 90 segundos.")
    first = infos[0][0]
    width, height = first["width"], first["height"]
    rotation = next((abs(int(s.get("rotation", 0))) for s in first.get("side_data_list", []) if "rotation" in s), 0)
    if rotation % 180 == 90:
        width, height = height, width
    if height > width:
        width, height = 720, 1280
    elif width > height:
        width, height = 1280, 720
    else:
        width = height = 720
    parts = []
    for i, (path, (_, duration, has_audio)) in enumerate(zip(paths, infos)):
        part = Path(output).parent / f"normalized-{i}.mp4"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1",
               "-i", str(path)]
        if not has_audio:
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        cmd += ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0",
                "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24",
                "-af", "aresample=48000,apad",
                "-t", f"{duration:.6f}", "-c:v", "libx264", "-preset", "ultrafast",
                "-crf", "21", "-pix_fmt", "yuv420p", "-threads", "1",
                "-filter_threads", "1", "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                "-ar", "48000", str(part)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        parts.append(part)
    listing = Path(output).parent / "join-list.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat",
                    "-safe", "1", "-i", str(listing), "-c", "copy",
                    "-movflags", "+faststart", str(output)],
                   check=True, capture_output=True, timeout=30)
    return _probe(output)[1]
