"""Bounded local video-evidence extraction (MD-VIS-01..04).

Stdlib-only wrapper around the system ffmpeg/ffprobe binaries. Patterns
adapted from kajisho5/ffmpeg-skill (MIT, 041d3f3): timestamped frame pulls
and tile contact sheets. No upstream code copied; editing/publishing
capabilities of that skill are out of scope.
"""

from __future__ import annotations

import hashlib
import tempfile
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
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bounded_int(name: str, value: object, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise VisualEvidenceError(f"{name} must be an integer in [{lo}, {hi}]")
    return value


def _atomic_replace(tmp: Path, out_path: Path) -> None:
    tmp.replace(out_path)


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
    streams = data.get("streams")
    if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
        raise VisualEvidenceError("ffprobe output has malformed streams")
    stream = next((s for s in streams if s.get("codec_type") == "video"), {})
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
        "audio_codec": next((s.get("codec_name") for s in streams
                             if s.get("codec_type") == "audio"), None),
        "size_bytes": _f(fmt.get("size"), int),
    }


def extract_frame(video: Path, at_ms: int, out_path: Path, max_width: int = 1280) -> dict:
    ffmpeg = _require("ffmpeg")
    _bounded_int("at_ms", at_ms, 0, 86400000)
    _bounded_int("max_width", max_width, 16, 7680)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.parent / (out_path.name + ".tmp")
    scale = f"scale='min({max_width},iw)':-2"
    proc = _run([ffmpeg, "-y", "-v", "error", "-ss", f"{at_ms / 1000:.3f}",
                 "-i", str(video), "-frames:v", "1", "-vf", scale, "-q:v", "3", "-f", "image2", str(tmp)])
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise VisualEvidenceError(f"frame extraction failed: {_err(proc)}")
    _atomic_replace(tmp, out_path)
    return {"artifact_name": out_path.name, "at_ms": int(at_ms), "sha256": sha256_file(out_path)}


def contact_sheet(video: Path, out_path: Path, *, every_ms: int = 30000,
                  max_frames: int = 12, cols: int = 4) -> dict:
    ffmpeg = _require("ffmpeg")
    _bounded_int("every_ms", every_ms, 100, 3600000)
    _bounded_int("max_frames", max_frames, 1, 200)
    _bounded_int("cols", cols, 1, 20)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = -(-max_frames // cols)
    vf = f"fps={1000 / every_ms},scale=320:-2,tile={cols}x{rows}"
    tmp = out_path.parent / (out_path.name + ".tmp")
    proc = _run([ffmpeg, "-y", "-v", "error", "-i", str(video),
                 "-frames:v", "1", "-vf", vf, "-f", "image2", str(tmp)])
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise VisualEvidenceError(f"contact sheet failed: {_err(proc)}")
    _atomic_replace(tmp, out_path)
    return {"artifact_name": out_path.name, "every_ms": int(every_ms), "max_frames": max_frames,
            "sha256": sha256_file(out_path)}


def detect_scene_changes(video: Path, *, threshold: float = 0.4, max_events: int = 20) -> list[int]:
    """Timestamps (integer ms) where ffmpeg scene score exceeds threshold. Bounded."""
    ffmpeg = _require("ffmpeg")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < float(threshold) < 1:
        raise VisualEvidenceError("threshold must be in (0, 1)")
    _bounded_int("max_events", max_events, 1, 1000)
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


def screen_changes_from_hashes(samples: list[tuple[int, int]], *, max_hamming: int = 10,
                                scene_events: list[int] | tuple[int, ...] = (),
                                guard_ms: int = 0) -> list[int]:
    """Pure core: timestamps where consecutive sampled aHashes diverge.

    A sample is dropped when it falls within guard_ms of a known scene
    cut, so intra-scene screen changes never duplicate scene events.
    Timestamps are the sampled (approximate) positions, not frame-accurate.
    """
    _bounded_int("max_hamming", max_hamming, 0, 64)
    _bounded_int("guard_ms", guard_ms, 0, 3600000)
    events: list[int] = []
    out: list[int] = []
    for (prev_ms, prev_hash), (cur_ms, cur_hash) in zip(samples, samples[1:]):
        if hamming(int(prev_hash), int(cur_hash)) <= max_hamming:
            continue
        if any(abs(cur_ms - e) <= guard_ms for e in scene_events):
            continue
        out.append(int(cur_ms))
    return out


def detect_screen_changes(video: Path, *, interval_ms: int = 5000, max_hamming: int = 10,
                          max_events: int = 20, max_samples: int = 240) -> list[int]:
    """Intra-scene screen-content changes (MD-VIS-03/#39): sample frames at a
    fixed interval, compare consecutive average hashes, and report changes
    that ffmpeg scene cuts do not already explain. Bounded and stdlib-only
    (ffmpeg + aHash); sample timestamps are approximate (i * interval_ms).
    """
    ffmpeg = _require("ffmpeg")
    _bounded_int("interval_ms", interval_ms, 100, 3600000)
    _bounded_int("max_hamming", max_hamming, 0, 64)
    _bounded_int("max_events", max_events, 1, 1000)
    _bounded_int("max_samples", max_samples, 1, 1000)
    scenes = detect_scene_changes(video, max_events=max_events)
    samples: list[tuple[int, int]] = []
    with tempfile.TemporaryDirectory(prefix="screen-samples-") as td:
        pattern = str(Path(td) / "frame%04d.png")
        vf = f"fps={1000 / interval_ms},scale=320:-2"
        proc = _run([ffmpeg, "-y", "-v", "error", "-i", str(video),
                     "-vf", vf, "-frames:v", str(max_samples), pattern])
        if proc.returncode != 0:
            raise VisualEvidenceError(f"screen sampling failed: {_err(proc)}")
        for i, frame in enumerate(sorted(Path(td).glob("frame*.png"))):
            samples.append((i * interval_ms, frame_average_hash(frame)))
    changes = screen_changes_from_hashes(samples, max_hamming=max_hamming,
                                         scene_events=scenes, guard_ms=interval_ms)
    return changes[:max_events]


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


def _ocr_fingerprint(item: dict) -> str | None:
    text = item.get("ocr_text")
    if not isinstance(text, str) or not text.strip():
        return None
    tokens = " ".join(text.lower().split())
    return hashlib.sha256(tokens.encode("utf-8")).hexdigest()


def dedup_frames(items: list[dict], *, max_hamming: int = 10) -> tuple[list[dict], list[dict]]:
    """Split items into kept/dropped. Exact sha256 always dedups; perceptual
    similarity dedups only when OCR text fingerprints also match (or are
    absent), so subtle screen changes (true->false, renamed variables)
    are never discarded on average-hash alone (MD-VIS-03/#39)."""
    kept: list[dict] = []
    dropped: list[dict] = []
    for item in items:
        duplicate = False
        for kept_item in kept:
            if item.get("sha256") and item.get("sha256") == kept_item.get("sha256"):
                duplicate = True
                break
            if hamming(int(item["ahash"]), int(kept_item["ahash"])) > max_hamming:
                continue
            mine, theirs = _ocr_fingerprint(item), _ocr_fingerprint(kept_item)
            if mine is None or theirs is None or mine == theirs:
                duplicate = True
                break
        (dropped if duplicate else kept).append(item)
    return kept, dropped


def evidence_record(*, creator_id: str, course_id: str, video_id: str, kind: str,
                    artifact_path: Path, start_ms: int | None = None, end_ms: int | None = None,
                    adapter_version: str = "visual-evidence-1", engine: str = "ffmpeg",
                    config: dict | None = None, verification_status: str = "unverified",
                    source_ref: str = "", platform: str = "youtube",
                    source_key: str | None = None) -> dict:
    """Unified evidence entry (MD-EVD-01 §6): producer of the exact shape
    `contracts.validate_evidence` accepts."""
    from .contracts import SCHEMA_VERSION, VERIFICATION_STATUSES, validate_evidence

    if verification_status not in VERIFICATION_STATUSES:
        raise VisualEvidenceError(f"unknown verification_status: {verification_status}")
    if not artifact_path.is_file():
        # Phantom evidence (no artifact) can never support a claim; the
        # creator-attribution gate in contracts.validate_claim relies on
        # every source-kind record pointing at a real artifact.
        raise VisualEvidenceError("evidence requires an existing artifact file")
    artifact_sha = sha256_file(artifact_path) if artifact_path.is_file() else None
    config_fp = hashlib.sha256(
        json.dumps(config or {}, sort_keys=True).encode("utf-8")).hexdigest()
    key = source_key or f"{platform}:{video_id}"
    identity = json.dumps(
        {"source_key": key, "kind": kind, "start_ms": start_ms, "end_ms": end_ms,
         "artifact_sha256": artifact_sha, "engine": engine,
         "adapter_version": adapter_version, "config_fingerprint": config_fp},
        sort_keys=True).encode("utf-8")
    record = {
        "schema_version": SCHEMA_VERSION,
        "evidence_id": hashlib.sha256(identity).hexdigest(),
        "source_key": key,
        "creator_id": creator_id,
        "course_id": course_id,
        "video_id": video_id,
        "kind": kind,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "artifact_name": artifact_path.name,
        "artifact_sha256": artifact_sha,
        "engine": engine,
        "adapter_version": adapter_version,
        "config_fingerprint": config_fp,
        "verification_status": verification_status,
        "source_ref": source_ref,
    }
    errors = validate_evidence(record)
    if errors:
        raise VisualEvidenceError(f"invalid evidence record: {errors}")
    return record
