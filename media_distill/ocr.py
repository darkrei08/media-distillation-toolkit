"""Generic OCR adapter (MD-OCR-02): tesseract subprocess, raw output preserved.

The adapter never corrects text. `raw_text` is exactly what the engine
emitted; any corrected interpretation belongs to a separate, later step.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path


def ocr_image(image_path: Path, *, lang: str = "eng", psm: int = 6, timeout: int = 300) -> dict:
    import re as _re

    if isinstance(psm, bool) or not isinstance(psm, int) or not 0 <= psm <= 13:
        raise ValueError("psm must be an integer in [0, 13]")
    if not isinstance(lang, str) or not _re.fullmatch(r"[A-Za-z0-9_+.-]+", lang or ""):
        raise ValueError("lang must be a tesseract language code")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("timeout must be positive")
    binary = shutil.which("tesseract")
    base = {
        "engine": "tesseract",
        "engine_version": None,
        "lang": lang,
        "psm": psm,
        "image_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest()
        if image_path.is_file() else None,
        "available": False,
        "raw_text": None,
        "error": None,
    }
    if binary is None:
        base["error"] = "tesseract not found on PATH"
        return base
    if not image_path.is_file():
        base["error"] = f"image does not exist: {image_path.name}"
        return base
    version = subprocess.run([binary, "--version"], capture_output=True, text=True,
                             timeout=60, check=False)
    first = (version.stdout or "").splitlines()
    base["engine_version"] = first[0] if first else None
    proc = subprocess.run(
        [binary, str(image_path), "stdout", "-l", lang, "--psm", str(psm)],
        capture_output=True, text=True, timeout=timeout, check=False,
    )
    if proc.returncode != 0:
        base["error"] = f"tesseract failed ({proc.returncode}): {(proc.stderr or '').strip()[-300:]}"
        return base
    base["available"] = True
    # Exact engine output, preserved byte-for-byte; normalization/correction
    # belongs to a separate stage and must never rewrite this field.
    base["raw_text"] = proc.stdout
    base["raw_sha256"] = hashlib.sha256(proc.stdout.encode("utf-8")).hexdigest()
    return base


def ocr_evidence_record(image_path: Path, *, creator_id: str, course_id: str, video_id: str,
                        start_ms: int | None = None, end_ms: int | None = None,
                        lang: str = "eng", psm: int = 6,
                        verification_status: str = "unverified", frame_artifact_name: str = "") -> dict:
    """OCR evidence linked to its source visual frame (never merged into it)."""
    from .visual_evidence import evidence_record

    result = ocr_image(image_path, lang=lang, psm=psm)
    if not result.get("available") or not result.get("raw_sha256"):
        raise ValueError(f"OCR unavailable for evidence record: {result.get('error')}")
    record = evidence_record(
        creator_id=creator_id, course_id=course_id, video_id=video_id, kind="ocr",
        artifact_path=image_path, start_ms=start_ms, end_ms=end_ms, engine="tesseract",
        adapter_version="ocr-adapter-1", verification_status=verification_status,
        source_ref=frame_artifact_name,
        config={"lang": lang, "psm": psm, "engine_version": result.get("engine_version")},
    )
    record["ocr_raw_text"] = result.get("raw_text")
    record["ocr_raw_sha256"] = result.get("raw_sha256")
    record["source_frame_artifact_name"] = frame_artifact_name or None
    return record


import re as _code_re

_CODE_LINE_RE = _code_re.compile(
    r"^(def |class |import |from \S+ import|return\b|if |elif |for |while |"
    r"print\(|\$ |\w[\w.]*\s*=|.*[;{}]\s*$|.*->.*|.*\w+\([^)]*\)\s*$)")


def extract_code_lines(text: str) -> list[str]:
    """Heuristic on-screen code lines from OCR text (MD-11/#25): stripped
    lines with code punctuation/keywords. Deterministic and conservative;
    prose lines without code markers are excluded."""
    out: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line and _CODE_LINE_RE.match(line):
            out.append(line)
    return out


def code_evidence_records(image_path: Path, *, creator_id: str, course_id: str, video_id: str,
                          at_ms: int = 0, lang: str = "eng", psm: int = 6) -> list[dict]:
    """repository_code evidence records for code lines OCR'd from a frame.
    Kept distinct from spoken/caption claims (kind=repository_code); each
    record points at the real frame artifact via the unified producer."""
    from .visual_evidence import evidence_record

    result = ocr_image(image_path, lang=lang, psm=psm)
    if not result.get("available") or not result.get("raw_sha256"):
        raise ValueError(f"OCR unavailable for code evidence: {result.get('error')}")
    records = []
    for line in extract_code_lines(result.get("raw_text") or ""):
        record = evidence_record(
            creator_id=creator_id, course_id=course_id, video_id=video_id,
            kind="repository_code", artifact_path=image_path,
            start_ms=int(at_ms), end_ms=int(at_ms), engine="tesseract",
            adapter_version="ocr-code-1", verification_status="unverified",
            config={"lang": lang, "psm": psm, "engine_version": result.get("engine_version")},
        )
        record["code_line"] = line
        records.append(record)
    return records
