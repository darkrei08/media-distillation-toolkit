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
    base["raw_text"] = proc.stdout.rstrip("\n")
    return base
