"""Media timestamp citations (WF-10 section 5).

Identity is a digest, never the times: ``segment_id`` follows WF-07's
segment grammar with ``segment_media:v1`` framing over the raw bytes of
``transcript_timed_hash``, decimal ``start_ms``/``end_ms`` and the
NT-1-lite segment bytes.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from urllib.parse import unquote as _unquote_once


def _fully_unquote(value: str) -> str:
    for _ in range(len(value) + 1):
        decoded = _unquote_once(value)
        if decoded == value:
            break
        value = decoded
    return value


# All checks below decode repeatedly: %252Fhome... must not bypass.
unquote = _fully_unquote

from .timed_transcript import nt1_lite, transcript_timed_hash

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_WINDOW_MS = 60000


def _require_hex64(value: object, field: str) -> str:
    if not isinstance(value, str) or not _HEX64.match(value):
        raise ValueError(f"{field} must be 64 lowercase hex characters")
    return value


def _require_ms(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def segment_id(record: Mapping, timed_hash_hex: str) -> str:
    """``SHA256("segment_media:v1" || 0x00 || hash_raw || 0x00 || start || 0x00 || end || 0x00 || nt1_bytes)``."""
    raw = bytes.fromhex(_require_hex64(timed_hash_hex, "transcript_timed_hash"))
    start = _require_ms(record.get("start_ms"), "start_ms")
    end = _require_ms(record.get("end_ms"), "end_ms")
    segment_bytes = nt1_lite(record.get("text", "")).encode("utf-8")
    payload = (
        b"segment_media:v1\x00" + raw + b"\x00"
        + str(start).encode("ascii") + b"\x00"
        + str(end).encode("ascii") + b"\x00"
        + segment_bytes
    )
    return hashlib.sha256(payload).hexdigest()


def format_ms(ms: int) -> str:
    """Format integer milliseconds as ``HH:MM:SS.mmm``."""
    _require_ms(ms, "ms")
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


_CRED_ASSIGNMENT = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\b\s*[:=]"
)


def _require_natural_key(value: object) -> str:
    # A canonical https URL as external_id is fine ('://' allowed: WF-04
    # canonicalizes it); host paths are not.
    if (
        not isinstance(value, str)
        or not value
        or value.count("|") != 2
        or any(not part for part in value.split("|"))
        or value.startswith("/")
        or "\\" in value
        or re.search(r"[^/\s|]+:[^/\s@|]+@", unquote(value))
        or unquote(value).count("://") > 1
        or _CRED_ASSIGNMENT.search(value)
        or _CRED_ASSIGNMENT.search(unquote(value))
        or ".." in re.split(r"[/\\|]", unquote(value))
        or any(part.startswith("/") for part in unquote(value).split("|"))
        or ".." in re.split(r"[/\\|]", value)
    ):
        raise ValueError(
            "natural_key must be a non-empty boundary|system|external_id string "
            "without a leading '/', '..' segments or backslash"
        )
    external_id = value.rsplit("|", 1)[-1]
    _parts = value.split("|")
    for _idx, component in enumerate(_parts):
        if component.startswith(("/", "\\")) or re.match(r"[A-Za-z]:[/\\]", component) or unquote(component).startswith(("/", "\\")) or re.match(r"[A-Za-z]:[/\\]", unquote(component)):
            raise ValueError(
                "natural_key components must not be absolute host paths"
            )
        _is_external = _idx == len(_parts) - 1
        if not _is_external and ("/" in component or "/" in unquote(component) or "\\" in unquote(component)):
            raise ValueError("natural_key boundary/system components must not contain '/'")
        if _is_external and "/" in component and "://" not in component:
            raise ValueError(
                "natural_key external_id must not embed a path unless it is an http/https URL"
            )
        if _is_external:
            _dec_ext = unquote(component)
            _tail_ext = _dec_ext.split("://", 1)[-1] if "://" in _dec_ext else _dec_ext
            _path_tail = _tail_ext[_tail_ext.find("/"):] if "/" in _tail_ext else _dec_ext
            if re.search(r"/{2,}(?:[^/\\\n]+/)+", _path_tail):
                raise ValueError(
                    "natural_key external_id must not embed a host path"
                )
        if _is_external and "://" in component:
            _tail = unquote(component).split("://", 1)[-1]
            _path_tail = _tail[_tail.find("/"):] if "/" in _tail else ""
            if re.search(r"/{2,}(?:[^/\\\n]+/)+", _path_tail):
                raise ValueError(
                    "natural_key external_id must not embed a host path"
                )
        if any(ch.isspace() for ch in component):
            raise ValueError("natural_key components must not contain whitespace")
    if external_id.startswith(("/", "\\")) or re.match(r"[A-Za-z]:[/\\]", external_id):
        raise ValueError(
            "natural_key external_id must not be an absolute host path"
        )
    if "://" in external_id or "://" in unquote(external_id):
        _decoded_ext = unquote(external_id)
        scheme = _decoded_ext.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise ValueError(
                "natural_key external_id scheme must be http or https when '://' is present"
            )
        _rest = _decoded_ext.split("://", 1)[1]
        _netloc = _rest.split("/", 1)[0]
        if not _netloc:
            raise ValueError(
                "natural_key external_id URL must have a non-empty host"
            )
        if "@" in _netloc or "@" in unquote(_netloc) or "?" in external_id or "#" in external_id:
            raise ValueError(
                "natural_key external_id URL must be canonical (no credentials, query or fragment)"
            )
    return value


def build_citation(
    record: Mapping,
    *,
    transcript_timed_hash_hex: str,
    processing_fingerprint: str,
    natural_key: str,
    window_ms: int = DEFAULT_WINDOW_MS,
) -> dict:
    """Build a citation record (keys sorted per CJ-1 when serialised)."""
    if not isinstance(window_ms, int) or isinstance(window_ms, bool) or window_ms <= 0:
        raise ValueError("window_ms must be a positive integer")
    natural_key = _require_natural_key(natural_key)
    start = _require_ms(record.get("start_ms"), "start_ms")
    end = _require_ms(record.get("end_ms"), "end_ms")
    window_index = start // window_ms
    return {
        "cross_window": end > (window_index + 1) * window_ms,
        "end_ms": end,
        "kind": "transcript",
        "natural_key": natural_key,
        "processing_fingerprint": _require_hex64(processing_fingerprint, "processing_fingerprint"),
        "segment_id": segment_id(record, transcript_timed_hash_hex),
        "start_ms": start,
        "transcript_timed_hash": _require_hex64(transcript_timed_hash_hex, "transcript_timed_hash"),
        "window_index": window_index,
    }


def resolve_citation(citation: Mapping, records_by_hash: Mapping) -> dict | None:
    """Resolve ``(transcript_timed_hash, segment_id)`` to the segment record, or None."""
    if citation.get("kind", "transcript") != "transcript":
        return None
    records = records_by_hash.get(citation.get("transcript_timed_hash"))
    if records is None:
        return None
    try:
        if transcript_timed_hash(list(records)) != citation.get("transcript_timed_hash"):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    for record in records:
        try:
            if segment_id(record, citation["transcript_timed_hash"]) == citation.get("segment_id"):
                return dict(record)
        except (ValueError, KeyError, TypeError):
            continue
    return None


def human_form(citation: Mapping) -> str:
    """``media:<external_id>@HH:MM:SS.mmm-HH:MM:SS.mmm``.

    ``external_id`` is the last ``|``-separated natural-key component;
    ``@`` and ``:`` inside it (and ``%``, first) are percent-encoded so
    the locator stays unambiguous.
    """
    natural_key = _require_natural_key(citation.get("natural_key"))
    external_id = natural_key.rsplit("|", 1)[-1]
    encoded = (
        external_id.replace("%", "%25").replace("@", "%40").replace(":", "%3A")
    )
    return f"media:{encoded}@{format_ms(citation['start_ms'])}-{format_ms(citation['end_ms'])}"
