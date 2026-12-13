#!/usr/bin/env python3
"""OCR comparative benchmark (MD-OCR-01/#41) on synthetic IDE/terminal/docs
fixtures generated with ffmpeg lavfi drawtext (known ground truth).

Engines: tesseract via media_distill.ocr (always attempted), RapidOCR via
rapidocr-onnxruntime when importable (else row = NOT RUN). PaddleOCR row is
NOT RUN by policy here (paddlepaddle wheel is out of proportion for a
benchmark; see docs/upstream-ledger.md). Metric: CER after whitespace
normalization (case-sensitive). Prints JSON rows to stdout; --out PATH also
writes them. Fixtures live in a temp dir and are never committed.
"""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

FIXTURES = [
    {
        "name": "ide-dark",
        "size": "1000x560",
        "bg": "0x232323",
        "color": "white",
        "fontsize": 30,
        "lines": [
            "def create_order(user_id):",
            "    order = Order(user_id=user_id)",
            "    return order.save()",
        ],
    },
    {
        "name": "terminal",
        "size": "1000x400",
        "bg": "black",
        "color": "0x66ff66",
        "fontsize": 28,
        "lines": [
            "$ php artisan test",
            "PASS  Tests\\Feature\\OrderTest",
            "Tests:  12 passed (48 assertions)",
        ],
    },
    {
        "name": "docs-light",
        "size": "1000x400",
        "bg": "white",
        "color": "black",
        "fontsize": 24,
        "lines": [
            "Laravel FormRequest validation",
            "class StoreOrderRequest extends FormRequest",
            "public function rules(): array",
        ],
    },
]


def normalize(text: str) -> str:
    return " ".join((text or "").split())


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ground_truth: str, hypothesis: str) -> float:
    gt = normalize(ground_truth)
    return round(levenshtein(gt, normalize(hypothesis)) / max(len(gt), 1), 4)


def make_fixture(spec: dict, out_dir: Path) -> Path:
    parts = []
    step = spec["fontsize"] + 30
    for i, line in enumerate(spec["lines"]):
        tf = out_dir / f"{spec['name']}-line{i}.txt"
        tf.write_text(line, encoding="utf-8")
        font = f"fontfile={FONT}:" if Path(FONT).is_file() else ""
        parts.append(
            f"drawtext={font}textfile={tf}:fontcolor={spec['color']}"
            f":fontsize={spec['fontsize']}:x=24:y={24 + i * step}"
        )
    out = out_dir / f"{spec['name']}.png"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"color=c={spec['bg']}:s={spec['size']}:d=1",
           "-vf", ",".join(parts), "-frames:v", "1", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError(f"fixture {spec['name']} generation failed: {proc.stderr[-300:]}")
    return out


def run_tesseract(path: Path) -> tuple[str, float]:
    from media_distill.ocr import ocr_image

    start = time.perf_counter()
    result = ocr_image(path)
    elapsed = time.perf_counter() - start
    return (result.get("raw_text") or "") if result.get("available") else "", elapsed


def run_rapidocr(path: Path, engine) -> tuple[str, float]:
    start = time.perf_counter()
    result = engine(str(path))
    if isinstance(result, tuple):
        result = result[0]
    elapsed = time.perf_counter() - start
    lines = [row[1] for row in (result or []) if row and len(row) > 1]
    return "\n".join(lines), elapsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        from rapidocr_onnxruntime import RapidOCR
        rapid = RapidOCR()
    except Exception:
        rapid = None
    rows: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="ocr-bench-") as td:
        td = Path(td)
        for spec in FIXTURES:
            image = make_fixture(spec, td)
            truth = "\n".join(spec["lines"])
            for engine_name, fn in (("tesseract", lambda p: run_tesseract(p)),
                                    ("rapidocr", lambda p: run_rapidocr(p, rapid) if rapid else ("", 0.0))):
                if engine_name == "rapidocr" and rapid is None:
                    rows.append({"fixture": spec["name"], "engine": engine_name,
                                 "status": "NOT RUN", "reason": "rapidocr-onnxruntime not importable"})
                    continue
                text, seconds = fn(image)
                rows.append({
                    "fixture": spec["name"], "engine": engine_name, "status": "MEASURED",
                    "cer": cer(truth, text), "elapsed_ms": int(round(seconds * 1000)),
                    "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                    "hypothesis": normalize(text)[:300],
                })
    payload = {"benchmark": "MD-OCR-01 synthetic fixtures (ffmpeg drawtext, DejaVuSansMono)", "rows": rows}
    text = json.dumps(payload, indent=2, sort_keys=True)
    print(text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
