"""Fixed ASR windows, crash-safe checkpoints, frame-OCR blocks (section 4).

Window boundaries are fixed arithmetic: ``[0, window_ms), ...``.
``expected_units`` never depends on content/VAD; VAD (when used) is a
sub-cut inside a window and is the transcriber's business, recorded in
the stage config fingerprint, not here.

Frame OCR blocks are provenance-local only: they sit beside Paperless
and must NEVER be written as a Paperless ``content`` field or a second
Paperless OCR writer. ``provenance_local=True`` on every block asserts
that; Paperless OCR remains the single writer (WF-03/WF-05).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import unquote, urlparse, urlunparse

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WINDOWS_ABS_PATH = re.compile(r"^[A-Za-z]:[\\/]")
DEFAULT_WINDOW_MS = 60000


def _check_window(window_ms: int) -> int:
    if isinstance(window_ms, bool) or not isinstance(window_ms, int) or window_ms <= 0:
        raise ValueError("window_ms must be a positive integer")
    return window_ms


def expected_units(duration_ms: int, window_ms: int = DEFAULT_WINDOW_MS) -> int:
    """``ceil(duration_ms / window_ms)``; 0 for an empty duration."""
    _check_window(window_ms)
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0:
        raise ValueError("duration_ms must be a non-negative integer")
    return -(-duration_ms // window_ms)


def unit_index_for_ms(t_ms: int, window_ms: int = DEFAULT_WINDOW_MS) -> int:
    _check_window(window_ms)
    if isinstance(t_ms, bool) or not isinstance(t_ms, int) or t_ms < 0:
        raise ValueError("t_ms must be a non-negative integer")
    return t_ms // window_ms


def _fully_unquote(value: str) -> str:
    # Decode repeatedly (bounded) so sanitization is idempotent:
    # foo%252Fbar -> foo/bar on the first pass, never foo%2Fbar that a
    # second pass would reduce differently.
    for _ in range(len(value) + 1):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return value


def _basename(value: str) -> str:
    # Trailing separators ("/home/alice/") must not yield an empty basename
    # that callers would replace with the full original path. Query/fragment
    # are stripped first: an output ref must never persist ?token=... .
    value = _fully_unquote(value)
    value = re.sub(r"(://)[^/@\s\"']+@", r"\1", value)
    value = re.split(r"[?#]", value)[0]
    base = re.split(r"[/\\]", value.rstrip("/\\"))[-1].strip()
    base = re.sub(r"^[^/\s]+:[^/\s@]+@", "", base)
    # A credential-shaped filename (password=abc.bin) must not survive
    # basename reduction either; redact here so every caller (top-level
    # strings, path keys, mark_done) emits the identical value.
    base = re.sub(r"(?i)\b(Bearer|Basic)\s+[^\s\"',;]+", r"\1 redacted", base)
    return re.sub(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\b\s*[:=]\s*(?:[\"'][^\n\"']*[\"']|[^\s\"',;]+)", r"\1=redacted", base)


_PATH_KEYS = {"path", "file", "filepath", "output_ref", "artifact", "output_file"}
_CONTENT_KEYS = {"text", "transcript", "transcript_text", "ocr_text", "caption", "captions", "subtitle", "subtitles", "content"}


def _canonicalize_url_token(match: re.Match) -> str:
    # scheme://host[:port]/path only: credentials, query tokens and
    # fragments never enter checkpoint metadata.
    raw = match.group(0)
    try:
        parsed = urlparse(raw)
        port = parsed.port
    except ValueError:
        return _basename(raw) or "redacted"
    if "://" in parsed.path:
        return _basename(raw) or "redacted"
    _decoded_path = _fully_unquote(parsed.path)
    if (
        re.search(r"/{2,}(?:[^/\\\n]+/)+", _decoded_path)
        or "\\" in _decoded_path
        or re.search(r"[A-Za-z]:[/\\]", _decoded_path)
    ):
        return _basename(raw) or "redacted"
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    return urlunparse((parsed.scheme.lower(), netloc, parsed.path, "", "", ""))


def _redact_embedded_paths(text: str) -> str:
    # Replace absolute-path tokens embedded in metadata strings by their
    # basename (GGA round 10): /a/b/c.txt -> c.txt, C:\\a\\b.txt -> b.txt.
    # Paths whose directory components contain spaces are matched first:
    # /home/Alice Smith/report.bin -> report.bin (extension-anchored), and
    # extensionless multi-segment paths /home/Alice Smith/report -> report.
    # Decode first: encoded paths (%2FAlice%20Smith%2F...) must meet the
    # same patterns as their literal form.
    text = _fully_unquote(text)
    text = re.sub(
        r"(?<![^\s\"'=\[,;|:(])\/(?:[^/\\\n]+/)+[^/\\\n]*\.[A-Za-z0-9]+(?=[\s\"'\])]|$)",
        lambda m: _basename(m.group(0)), text)
    text = re.sub(
        r"(?<![^\s\"'=\[,;|:(])\/(?:[^/\\\n]+/)+[^/\\\n]+",
        lambda m: _basename(m.group(0)), text)
    text = re.sub(r"(?i)\b(Bearer|Basic)\s+[^\s\"',;]+", r"\1 redacted", text)
    text = re.sub(r"[^\s/\"']+:[^\s/\"'@]+@[^\s/\"']+", lambda m: m.group(0).rsplit("@", 1)[-1], text)
    text = re.sub(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\b\s*[:=]\s*(?:[\"'][^\n\"']*[\"']|[^\s\"',;]+)", r"\1=redacted", text)
    text = re.sub(r"(?i)\b(?!(?:https?|ftp):)[A-Za-z][A-Za-z0-9+.\-]*:[^\s\"']*//[^\s\"']+", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"https?://[^\s\"']+", _canonicalize_url_token, text, flags=re.IGNORECASE)
    # file: URLs and UNC-style //server/share paths are host references:
    # only the final component may remain.
    text = re.sub(r"file://[^\s\"']+", lambda m: _basename(m.group(0)), text, flags=re.IGNORECASE)
    text = re.sub(r"file:/[^\s\"']+", lambda m: _basename(m.group(0)), text, flags=re.IGNORECASE)
    text = re.sub(r"(?<![^\s\"'=\[,;|:(])//[^\s/\\]+(?:/[^\s/\\]+)+", lambda m: _basename(m.group(0)), text)
    # Windows paths whose segments contain spaces (matched before the
    # token forms): C:\Users\Alice Smith\out.bin -> out.bin.
    text = re.sub(r"[A-Za-z]:\\[^\\\n]+(?:\\[^\\\n]+)+", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"\\\\[^\\\n]+(?:\\[^\\\n]+)+", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"[A-Za-z]:\\(?:[^\\\s]+\\)+[^\\\s]*", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"\\\\(?:[^\\\s]+\\)+[^\\\s]*", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"(?<![A-Za-z])[A-Za-z]:(?:/[^/\s\"' ]+)+", lambda m: _basename(m.group(0)), text)
    text = re.sub(r"(?<![\w/:])(?:/[^\s/\\]+){2,}", lambda m: _basename(m.group(0)), text)
    # Single-component absolute paths with a file extension (/file.mp4).
    text = re.sub(r"(?<![^\s,;|:])/(?:[^\s/\\]+\.)+[^\s/\\]+", lambda m: _basename(m.group(0)), text)
    return text


def _sanitize_output(value: object, _key: str = "", _top: bool = True) -> object:
    """Strip host paths from checkpoint metadata, preserving content.

    Contract: a top-level STRING result from ``process_fn`` is an output
    reference (run_windows stores strings as output_ref), so it is always
    basename-reduced - first-run and resumed returns stay identical.
    Inside mappings: values under content keys (``text``, ``transcript``,
    ``ocr_text``, ``caption``, ``content``, ``*_text``) are primary content
    and preserved verbatim; values under path-suggesting keys are always
    basename-reduced; any OTHER string that is an absolute path (leading
    '/' or Windows drive, whitespace allowed) is basename-reduced so no
    host path reaches checkpoint metadata under an unrecognized key.
    """
    if isinstance(value, str):
        key_l = _key.lower() if isinstance(_key, str) else ""
        _dec = _fully_unquote(value)
        _is_abs_path = (
            _dec.startswith("\\")
            or _WINDOWS_ABS_PATH.match(_dec)
            or _WINDOWS_ABS_PATH.match(value)
        )
        if _top:
            return _basename(value) or value
        if key_l in _CONTENT_KEYS:
            return value
        if _is_abs_path:
            return _basename(value) or value
        if key_l in _PATH_KEYS or key_l.endswith(("_path", "_file")):
            return _basename(value) or value
        if value.startswith(("/", "\\")) or _dec.startswith(("/", "\\")) or _WINDOWS_ABS_PATH.match(value):
            return _basename(value) or value
        return _redact_embedded_paths(value)
    if isinstance(value, Mapping):
        # Canonicalize keys to their JSON round-trip form: int key 1 must
        # emit as "1" on the first run too, else resume (JSON) differs.
        def _canon_key(k: object) -> str:
            if isinstance(k, str):
                return _redact_embedded_paths(k)
            if isinstance(k, bool):
                return "true" if k else "false"
            if k is None:
                return "null"
            return _redact_embedded_paths(str(k))
        # Timing is integer milliseconds only: a float under a timing key
        # (start_ms, duration_seconds, ...) is rejected, never emitted.
        # The check descends into lists/tuples/nested mappings.
        def _contains_bad_timing(v: object) -> bool:
            if isinstance(v, bool):
                return True
            if isinstance(v, float):
                return True
            if isinstance(v, str):
                return True
            if isinstance(v, Mapping):
                return any(_contains_bad_timing(i) for i in v.values())
            if isinstance(v, (list, tuple)):
                return any(_contains_bad_timing(i) for i in v)
            return False
        def _is_timing_key(k: str) -> bool:
            return bool(
                re.search(r"_(ms|s|sec|seconds)$", k)
                or re.search(r"[a-z](Ms|Seconds?|Sec|S)$", k)
                or k.lower() in ("duration", "timestamp", "elapsed", "seconds", "milliseconds")
            )
        for _k, _item in value.items():
            if isinstance(_k, str) and _is_timing_key(_k) and _contains_bad_timing(_item):
                raise ValueError(f"{_k}: timing values must be integer milliseconds, not float or numeric strings")
            # A seconds-named key carrying any numeric value (even int)
            # is a timing in seconds, not integer milliseconds: reject.
            if isinstance(_k, str) and re.search(r"(?i)(seconds?|sec|_s)$", _k) and _contains_bad_timing(_item) is False:
                def _contains_numeric(v: object) -> bool:
                    if isinstance(v, bool):
                        return False
                    if isinstance(v, (int, float)):
                        return True
                    if isinstance(v, Mapping):
                        return any(_contains_numeric(i) for i in v.values())
                    if isinstance(v, (list, tuple)):
                        return any(_contains_numeric(i) for i in v)
                    return False
                if _contains_numeric(_item):
                    raise ValueError(f"{_k}: timing values must be integer milliseconds, not seconds")
        # Credential-named keys (api_key, auth_token, ...) never emit their
        # value, whatever shape it has.
        _cred_key = re.compile(r"(?i)(?:^|[^a-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)s?(?:$|[^a-z0-9])|[a-z](?:Token|Secret|Password|ApiKey|AccessKey|Authorization|Credential)|(?i:(?:token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)s?)(?:[A-Z]|$|[^A-Za-z0-9])")
        _cred_assign = re.compile(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\b\s*[:=]")
        sanitized: dict[str, object] = {}
        for k, item in value.items():
            canon = _canon_key(k)
            if canon in sanitized:
                raise ValueError(f"key collision after sanitization: {canon!r}")
            sanitized[canon] = (
                "redacted"
                if isinstance(k, str) and (_cred_key.search(k) or _cred_assign.search(k))
                else _sanitize_output(item, k if isinstance(k, str) else "", _top=False)
            )
        return sanitized
    if isinstance(value, float):
        raise ValueError("float values must not be emitted; timings are integer milliseconds")
    if isinstance(value, list):
        return [_sanitize_output(item, _key, _top=False) for item in value]
    if isinstance(value, tuple):
        # Tuples normalize to lists: JSON checkpoint round-trip would
        # otherwise change the type between first run and resume.
        return [_sanitize_output(item, _key, _top=False) for item in value]
    return value


def _atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True, ensure_ascii=False, allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


_UNSET = object()  # distinguishes "no output" from an explicit None output


class CheckpointStore:
    """One JSON file per unit: ``unit_index``, ``unit_hash``, ``status``, ``output_ref``."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, unit_index: int) -> Path:
        return self.root / f"unit-{unit_index:06d}.json"

    def mark_done(self, unit_index: int, unit_hash: str, output_ref: object, output: object = _UNSET) -> dict:
        if not isinstance(unit_hash, str) or not _HEX64.match(unit_hash):
            raise ValueError("unit_hash must be 64 lowercase hex characters")
        # Basename only (both separators, query/fragment stripped via
        # _basename): host paths and tokens must not enter the checkpoint.
        text = output_ref if isinstance(output_ref, str) else "" if output_ref is None else str(output_ref)
        # str() of a mapping/list keeps credential values ({"api_key": ...}):
        # scrub quote-aware credential assignments before basename reduction.
        text = re.sub(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?[\"']?\s*[:=]\s*(?:[\"'][^\n\"']*[\"']|[^\s\"',;\}]+)" , r"\1=redacted", text)
        if not text or text.endswith(("/", "\\")):
            raise ValueError("output_ref: must have a non-empty basename")
        basename = _basename(text)
        if not basename:
            raise ValueError("output_ref: must have a non-empty basename")
        basename = _redact_embedded_paths(basename)
        record: dict = {
            "unit_index": unit_index,
            "unit_hash": unit_hash,
            "status": "done",
            "output_ref": basename,
        }
        if output is not _UNSET:
            record["output"] = _sanitize_output(output)
        _atomic_write_json(self._path(unit_index), record)
        return record

    def load(self, unit_index: int) -> dict | None:
        path = self._path(unit_index)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None


def _unit_parts(unit: object) -> tuple[int, str | None]:
    if isinstance(unit, bool):
        raise ValueError("unit must be an index or a mapping with unit_index")
    if isinstance(unit, int):
        return unit, None
    if isinstance(unit, Mapping):
        index = unit.get("unit_index", unit.get("index"))
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError("unit mapping must carry an integer unit_index")
        unit_hash = unit.get("unit_hash", unit.get("hash"))
        if unit_hash is not None and not isinstance(unit_hash, str):
            raise ValueError("unit_hash must be a string when supplied")
        return index, unit_hash
    raise ValueError("unit must be an index or a mapping with unit_index")


def run_windows(
    units: Iterable,
    process_fn: Callable,
    store: CheckpointStore,
    resume: bool = True,
) -> list:
    """Process missing units only; completed units are checkpointed crash-safely.

    ``process_fn(unit)`` returns an output. String outputs are stored as
    ``output_ref``; any other JSON-serializable output is stored under
    ``output`` and returned verbatim on resume, so a resumed run returns
    exactly the uninterrupted run's outputs. Outputs are sanitized
    (absolute paths reduced to basenames, recursively) before storing
    and before returning, so first-run and resumed returns are identical.
    A raise from ``process_fn`` propagates with earlier units already
    checkpointed.
    """
    outputs = []
    for unit in units:
        index, unit_hash = _unit_parts(unit)
        # Reuse only on an exact hash match (explicit hash, else the
        # deterministic per-index fallback): a hashless incoming unit
        # must never inherit a save made under a different explicit hash.
        effective_hash = unit_hash if unit_hash is not None else hashlib.sha256(f"unit-{index}".encode("ascii")).hexdigest()
        if resume:
            saved = store.load(index)
            if saved is not None and saved.get("status") == "done" and saved.get("unit_hash") == effective_hash:
                # Never trust the checkpoint verbatim: sanitize on the way
                # out exactly as fresh results are sanitized.
                outputs.append(_sanitize_output(saved.get("output", saved.get("output_ref"))))
                continue
        result = _sanitize_output(process_fn(unit))
        if isinstance(result, str):
            store.mark_done(index, effective_hash, result)
        else:
            store.mark_done(index, effective_hash, f"unit-{index:06d}", output=result)
        outputs.append(result)
    return outputs


@runtime_checkable
class Transcriber(Protocol):
    """Injectable ASR interface: one fixed window in, CJ-1 records out.

    Production promotion is gated (docs/asr-gate-evidence.md); tests use
    a stub implementing this protocol end-to-end.
    """

    def transcribe_window(self, unit: Mapping) -> list[dict]:
        ...


@dataclass
class FrameOcrBlock:
    """Provenance-local frame OCR block. Never a Paperless content field."""

    frame_hash: str
    t_ms: int
    bbox: object
    text: str
    confidence: int | None
    provenance_local: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.frame_hash, str) or not _HEX64.match(self.frame_hash):
            raise ValueError("frame_hash must be 64 lowercase hex characters")
        # bbox is metadata: four finite numbers [x0, y0, x1, y1] only, so a
        # host-path string can never be copied into an emitted block.
        bbox = self.bbox
        if (
            not isinstance(bbox, (list, tuple))
            or len(bbox) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bbox)
        ):
            raise ValueError("bbox must be [x0, y0, x1, y1] finite numeric coordinates")
        self.bbox = [round(float(v)) for v in bbox]
        if isinstance(self.t_ms, bool) or not isinstance(self.t_ms, int) or self.t_ms < 0:
            raise ValueError("t_ms must be a non-negative integer millisecond value")
        if self.confidence is not None and (
            isinstance(self.confidence, bool)
            or not isinstance(self.confidence, int)
            or not (0 <= self.confidence <= 10000)
        ):
            raise ValueError("confidence must be None or integer basis points 0..10000")

    def to_dict(self) -> dict:
        return {
            "bbox": self.bbox,
            "confidence": self.confidence,
            "frame_hash": self.frame_hash,
            "provenance_local": True,
            "t_ms": self.t_ms,
            "text": self.text,
        }


def build_frame_ocr_blocks(frames: Iterable, ocr_fn: Callable) -> list[FrameOcrBlock]:
    """Build blocks from injected ``ocr_fn(frame)``.

    ``frames`` items are mappings with ``frame_hash`` (hex64), ``t_ms``
    and ``bbox``. ``ocr_fn`` returns ``(text, confidence)``, a mapping
    with ``text``/``confidence``, or a plain string (confidence None).
    """
    blocks = []
    for frame in frames:
        if not isinstance(frame, Mapping):
            raise ValueError("frame must be a mapping with frame_hash, t_ms, bbox")
        frame_hash = frame.get("frame_hash")
        if not isinstance(frame_hash, str) or not _HEX64.match(frame_hash):
            raise ValueError("frame_hash must be 64 lowercase hex characters")
        t_ms = frame.get("t_ms")
        if isinstance(t_ms, bool) or not isinstance(t_ms, int) or t_ms < 0:
            raise ValueError("t_ms must be a non-negative integer")
        result = ocr_fn(frame)
        if isinstance(result, str):
            text, confidence = result, None
        elif isinstance(result, Mapping):
            text, confidence = result.get("text", ""), result.get("confidence")
        else:
            text, confidence = result[0], result[1]
        if not isinstance(text, str):
            raise ValueError("ocr text must be a string")
        if confidence is not None and (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence)
            or not (0.0 <= float(confidence) <= 1.0)
        ):
            raise ValueError("confidence must be a finite number between 0 and 1")
        blocks.append(
            FrameOcrBlock(
                frame_hash=frame_hash,
                t_ms=t_ms,
                bbox=frame.get("bbox"),
                text=text,
                confidence=(round(float(confidence) * 10000) if confidence is not None else None),
            )
        )
    return blocks
