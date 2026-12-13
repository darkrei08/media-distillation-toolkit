"""Bounded local video-evidence extraction (MD-VIS-01..04).

Stdlib-only wrapper around the system ffmpeg/ffprobe binaries. Patterns
adapted from kajisho5/ffmpeg-skill (MIT, 041d3f3): timestamped frame pulls
and tile contact sheets. No upstream code copied; editing/publishing
capabilities of that skill are out of scope.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path


class VisualEvidenceError(RuntimeError):
    pass


def _require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise VisualEvidenceError(f"{tool} not found on PATH")
    return path


def _run(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise VisualEvidenceError(f"command failed: {cmd[0]}: {error}") from error


def _err(proc: subprocess.CompletedProcess) -> str:
    return (proc.stderr or "").strip()[-300:]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def probe_media(path: Path) -> dict:
    ffprobe = _require("ffprobe")
    if not path.is_file():
        raise VisualEvidenceError(f"media file does not exist: {path.name}")
    proc = _run([ffprobe, "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)])
    if proc.returncode != 0:
        raise VisualEvidenceError(f"ffprobe failed: {_err(proc)}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise VisualEvidenceError(f"ffprobe output is not JSON: {error}") from error
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    fmt = data.get("format", {})
    def _f(v, cast):
        try:
            return cast(v)
        except (TypeError, ValueError):
            return None
    fps = None
    rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or ""
    if "/" in rate:
        num, den = rate.split("/", 1)
        if float(den or 0) > 0:
            fps = float(num) / float(den)
    return {
        "duration_ms": (int(round(float(fmt["duration"]) * 1000)) if _f(fmt.get("duration"), float) is not None else None),
        "width": _f(stream.get("width"), int),
        "height": _f(stream.get("height"), int),
        "fps": fps,
        "video_codec": stream.get("codec_name"),
        "audio_codec": next((s.get("codec_name") for s in data.get("streams", [])
                             if s.get("codec_type") == "audio"), None),
        "size_bytes": _f(fmt.get("size"), int),
    }


def extract_frame(video: Path, at_ms: int, out_path: Path, max_width: int = 1280) -> dict:
    ffmpeg = _require("ffmpeg")
    if at_ms < 0:
        raise VisualEvidenceError("at_ms must be non-negative")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    scale = f"scale='min({max_width},iw)':-2"
    proc = _run([ffmpeg, "-y", "-v", "error", "-ss", f"{at_ms / 1000:.3f}",
                 "-i", str(video), "-frames:v", "1", "-vf", scale, "-q:v", "3", str(out_path)])
    if proc.returncode != 0 or not out_path.is_file():
        raise VisualEvidenceError(f"frame extraction failed: {_err(proc)}")
    return {"artifact_name": out_path.name, "at_ms": int(at_ms), "sha256": sha256_file(out_path)}


def contact_sheet(video: Path, out_path: Path, *, every_ms: int = 30000,
                  max_frames: int = 12, cols: int = 4) -> dict:
    ffmpeg = _require("ffmpeg")
    if every_ms <= 0 or max_frames <= 0 or cols <= 0:
        raise VisualEvidenceError("every_ms, max_frames and cols must be positive")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = -(-max_frames // cols)
    vf = f"fps={1000 / every_ms},scale=320:-2,tile={cols}x{rows}"
    proc = _run([ffmpeg, "-y", "-v", "error", "-i", str(video),
                 "-frames:v", "1", "-vf", vf, str(out_path)])
    if proc.returncode != 0 or not out_path.is_file():
        raise VisualEvidenceError(f"contact sheet failed: {_err(proc)}")
    return {"artifact_name": out_path.name, "every_ms": int(every_ms), "max_frames": max_frames,
            "sha256": sha256_file(out_path)}


def detect_scene_changes(video: Path, *, threshold: float = 0.4, max_events: int = 20) -> list[int]:
    """Timestamps (integer ms) where ffmpeg scene score exceeds threshold. Bounded."""
    ffmpeg = _require("ffmpeg")
    vf = f"select='gt(scene,{threshold})',metadata=print:key=lavfi.scene_score"
    proc = _run([ffmpeg, "-v", "info", "-i", str(video), "-vf", vf, "-f", "null", "-"])
    if proc.returncode != 0:
        raise VisualEvidenceError(f"scene detection failed: {_err(proc)}")
    times: list[int] = []
    for line in (proc.stderr or "").splitlines():
        line = line.strip()
        if "pts_time:" in line:
            try:
                times.append(int(round(float(line.rsplit("pts_time:", 1)[1].split()[0]) * 1000)))
            except (ValueError, IndexError):
                pass
        if len(times) >= max_events:
            break
    return times


def frame_average_hash(image_path: Path) -> int:
    """64-bit average hash of an image via ffmpeg grayscale 8x8 decode."""
    ffmpeg = _require("ffmpeg")
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(image_path),
                          "-vf", "scale=8:8,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=120, check=False).stdout
    if len(raw) != 64:
        raise VisualEvidenceError(f"average hash needs 64 gray bytes, got {len(raw)}")
    mean = sum(raw) / 64.0
    bits = 0
    for i, value in enumerate(raw):
        if value >= mean:
            bits |= 1 << i
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def dedup_frames(items: list[dict], *, max_hamming: int = 10) -> tuple[list[dict], list[dict]]:
    """Split {path, ahash} items into kept and near-duplicate dropped."""
    kept: list[dict] = []
    dropped: list[dict] = []
    for item in items:
        if any(hamming(int(item["ahash"]), int(k["ahash"])) <= max_hamming for k in kept):
            dropped.append(item)
        else:
            kept.append(item)
    return kept, dropped


def evidence_record(*, creator_id: str, course_id: str, video_id: str, kind: str,
                    artifact_path: Path, start_ms: int | None = None, end_ms: int | None = None,
                    adapter_version: str = "visual-evidence-1",
                    config: dict | None = None, verification_status: str = "unverified",
                    source_ref: str = "") -> dict:
    """Unified evidence entry (MD-EVD-01 §6 contract fields)."""
    return {
        "creator_id": creator_id,
        "course_id": course_id,
        "video_id": video_id,
        "kind": kind,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "artifact_name": artifact_path.name,
        "artifact_sha256": sha256_file(artifact_path) if artifact_path.is_file() else None,
        "adapter_version": adapter_version,
        "config_fingerprint": hashlib.sha256(
            json.dumps(config or {}, sort_keys=True).encode("utf-8")).hexdigest()[:16],
        "verification_status": verification_status,
        "source_ref": source_ref,
    }
