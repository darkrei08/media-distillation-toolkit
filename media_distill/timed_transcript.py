"""Timed captions -> CJ-1 records (WF-10 section 5, WF-07 section 1.2).

Records are ``{start_ms, end_ms, speaker, text}`` with integer
millisecond bounds and NT-1-lite text. NT-1-lite here is the WF-07 NT-1
subset implementable on stdlib alone: NFC normalisation, CRLF/CR->LF,
NBSP/Zs->space, tab->space, C0 (except LF/FF) and DEL deletion, per-line
space collapse/trim, 3+ LF collapse, boundary strip. Deviation from
full NT-1: the Unicode 16.0 pin is NOT claimed; the runtime unicodedata
version applies and must be recorded in the processing fingerprint.

Out-of-order cues (``start_ms`` earlier than the previous cue's start)
are quarantined record-level, never silently sorted. Gaps and overlaps
are kept as-is. Rolling-caption dedup is a separate named stage
(:func:`dedupe_rolling`), never parse-time mutation.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote as _unquote_once


def _fully_unquote(value: str) -> str:
    for _ in range(len(value) + 1):
        decoded = _unquote_once(value)
        if decoded == value:
            break
        value = decoded
    return value


# Speaker checks decode repeatedly: %252Fhome... must not bypass.
unquote = _fully_unquote

__all__ = [
    "TimedParseResult",
    "cj1_dumps",
    "dedupe_rolling",
    "nt1_lite",
    "parse_timed_transcript",
    "transcript_timed_hash",
]


def nt1_lite(text: str) -> str:
    """NT-1-lite canonicalisation (see module docstring for the subset)."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    out = unicodedata.normalize("NFC", text)
    if out.startswith("\ufeff"):
        out = out[1:]
    out = out.replace("\r\n", "\n").replace("\r", "\n")
    chars = []
    for ch in out:
        if ch == "\t" or ch == "\u00a0" or unicodedata.category(ch) == "Zs":
            chars.append(" ")
        elif ch in ("\n", "\f"):
            chars.append(ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            continue
        else:
            chars.append(ch)
    lines = [" ".join(part for part in line.split(" ") if part) for line in "".join(chars).split("\n")]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip(" \n")


def cj1_dumps(value: object) -> str:
    """Canonical JSON per WF-07 CJ-1: sorted keys, no whitespace, floats forbidden."""
    if isinstance(value, float):
        raise ValueError("floats are forbidden in CJ-1")
    if isinstance(value, dict):
        normalized: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("CJ-1 keys must be strings")
            nkey = unicodedata.normalize("NFC", key)
            if nkey in normalized:
                raise ValueError("CJ-1 keys collide after NFC normalization")
            normalized[nkey] = item
        parts = []
        for key in sorted(normalized.keys()):
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + cj1_dumps(normalized[key]))
        return "{" + ",".join(parts) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(cj1_dumps(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(unicodedata.normalize("NFC", value), ensure_ascii=False)
    raise ValueError(f"value of type {type(value).__name__} is not CJ-1-encodable")


@dataclass
class TimedParseResult:
    records: list[dict] = field(default_factory=list)
    quarantine: list[dict] = field(default_factory=list)


def _ms(hours: int, minutes: int, seconds: int, frac: str, frac_scale: int) -> int:
    # frac_scale is digits per unit: 3 = milliseconds, 2 = centiseconds.
    value = int(frac.ljust(frac_scale, "0")[:frac_scale]) if frac else 0
    if frac_scale == 2:
        value *= 10
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + value


_TS3 = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})\.(\d{1,3})$")
_TS_COMMA = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2}),(\d{1,3})$")
_TS_ASS = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{1,2})$")


def _parse_ts(token: str, kind: str) -> int | None:
    token = token.strip()
    if kind == "ass":
        m = _TS_ASS.match(token)
        if not m:
            return None
        return _ms(int(m[1]), int(m[2]), int(m[3]), m[4], 2)
    m = (_TS_COMMA if kind == "srt" else _TS3).match(token)
    if not m:
        return None
    hours = int(m[1]) if m[1] else 0
    return _ms(hours, int(m[2]), int(m[3]), m[4], 3)


_TAG = re.compile(r"<[^>]+>")
_VOICE = re.compile(r"<v\s+([^>]+)>(.*?)</v>", re.DOTALL | re.IGNORECASE)
_OVERRIDE = re.compile(r"\{[^}]*\}")


def _clean_text(raw: str, kind: str) -> tuple[str, str | None]:
    speaker = None
    text = raw
    if kind == "vtt":
        m = _VOICE.search(text)
        if m:
            speaker = html.unescape(m[1].strip().strip('"'))
            if re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", speaker) or re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", unquote(speaker)) or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", speaker) or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", unquote(speaker)):
                # Credential-shaped voice label: never emit as metadata.
                speaker = None
            elif re.search(r"[^/\s]+:[^/\s@]+@", speaker) or re.search(r"[^/\s]+:[^/\s@]+@", unquote(speaker)):
                # Scheme-less userinfo (alice:secret@example.com): keep
                # only the host, never the credential.
                speaker = unquote(speaker).rsplit("@", 1)[-1].split("/")[0] or None
            elif "://" in speaker:
                # URL-shaped voice label: keep only the host, never
                # userinfo credentials or query tokens.
                speaker = unquote(speaker)
                speaker = re.sub(r"(://)[^/@\s]+@", r"\1", speaker)
                speaker = re.split(r"[?#]", speaker)[0]
                speaker = speaker.split("://", 1)[1].split("/")[0] or None
            elif "/" in speaker or "\\" in speaker or "/" in unquote(speaker) or "\\" in unquote(speaker):
                # Path-shaped voice labels are metadata leakage, not a
                # speaker name: keep only the final component (decoded,
                # so %2Fhome%2Falice%2Fvoice cannot bypass as "speaker").
                speaker = re.split(r"[/\\]", unquote(speaker))[-1].strip() or None
            if speaker is not None and (re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", speaker) or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", speaker)):
                # Basename reduction can itself leave a credential-shaped
                # final component (password=secret): never emit it.
                speaker = None
            text = _VOICE.sub(lambda mm: mm[2], text, count=1)
        text = _TAG.sub("", text)
    elif kind == "ass":
        text = _OVERRIDE.sub("", text)
        text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
        text = _TAG.sub("", text)
    else:  # srt: no speaker markup; tags are styling only
        text = _TAG.sub("", text)
    return nt1_lite(html.unescape(text)), speaker


def _blocks(text: str) -> list[str]:
    return [b for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")) if b.strip()]


def _parse_vtt(text: str) -> list[tuple[int, int, str | None, str]]:
    out = []
    for block in _blocks(text):
        lines = block.split("\n")
        idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if idx is None:
            continue  # WEBVTT header / NOTE / region blocks
        left, _, right = lines[idx].partition("-->")
        start, end = _parse_ts(left, "vtt"), _parse_ts(right.split()[0] if right.split() else "", "vtt")
        if start is None or end is None:
            continue
        txt, speaker = _clean_text("\n".join(lines[idx + 1:]), "vtt")
        out.append((start, end, speaker, txt))
    return out


def _parse_srt(text: str) -> list[tuple[int, int, str | None, str]]:
    out = []
    for block in _blocks(text):
        lines = block.split("\n")
        idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if idx is None:
            continue
        left, _, right = lines[idx].partition("-->")
        start, end = _parse_ts(left, "srt"), _parse_ts(right.split()[0] if right.split() else "", "srt")
        if start is None or end is None:
            continue
        txt, _ = _clean_text("\n".join(lines[idx + 1:]), "srt")
        out.append((start, end, None, txt))
    return out


def _parse_ass(text: str) -> list[tuple[int, int, str | None, str]]:
    out = []
    fmt: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("format:"):
            fmt = [p.strip().lower() for p in stripped.split(":", 1)[1].split(",")]
        elif stripped.lower().startswith("dialogue:") and fmt and "start" in fmt and "end" in fmt and "text" in fmt:
            # Split on every comma, then merge any excess fields into the
            # Text column (wherever Format placed it): Text may contain
            # commas, and Format may legally declare fields after Text.
            fields = stripped.split(":", 1)[1].split(",")
            if len(fields) < len(fmt):
                continue
            if len(fields) > len(fmt):
                text_idx = fmt.index("text")
                excess = len(fields) - len(fmt)
                fields = (
                    fields[:text_idx]
                    + [",".join(fields[text_idx:text_idx + excess + 1])]
                    + fields[text_idx + excess + 1:]
                )
            row = dict(zip(fmt, fields))
            start, end = _parse_ts(row["start"], "ass"), _parse_ts(row["end"], "ass")
            if start is None or end is None:
                continue
            txt, _ = _clean_text(row["text"], "ass")
            out.append((start, end, None, txt))
    return out


def detect_format(text: str) -> str:
    if text.lstrip("\ufeff").startswith("WEBVTT"):
        return "vtt"
    if "[Events]" in text or "Dialogue:" in text:
        return "ass"
    return "srt"


def parse_timed_transcript(content: str, format: str | None = None) -> TimedParseResult:
    """Parse WebVTT/SRT/ASS into CJ-1 records plus a quarantine list.

    Empty-text cues are skipped. Cues whose start precedes the previous
    cue's start are quarantined with reason ``out_of_order_cue`` and are
    not included in ``records``.
    """
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    fmt = (format or detect_format(content)).lower()
    raw = {"vtt": _parse_vtt, "srt": _parse_srt, "ass": _parse_ass}.get(fmt)
    if raw is None:
        raise ValueError(f"unsupported timed caption format: {fmt!r}")
    result = TimedParseResult()
    previous_start: int | None = None
    for index, (start, end, speaker, txt) in enumerate(raw(content)):
        if not txt:
            continue
        record = {"start_ms": start, "end_ms": end, "speaker": speaker, "text": txt}
        if start < 0 or end < start:
            result.quarantine.append(
                {"reason": "invalid_cue_bounds", "index": index, "record": record}
            )
            continue
        if previous_start is not None and start < previous_start:
            result.quarantine.append(
                {"reason": "out_of_order_cue", "index": index, "record": record}
            )
            continue
        previous_start = start
        result.records.append(record)
    return result


def dedupe_rolling(records: list[dict], enabled: bool) -> list[dict]:
    """Named rolling-caption dedup stage (not part of parsing).

    Consecutive identical text collapses to the first record; a record
    whose text extends the previous kept text (prefix roll) keeps only
    the new suffix. Timings are those of the emitting cue.
    """
    if not enabled:
        return [dict(r) for r in records]
    out: list[dict] = []
    for record in records:
        current = dict(record)
        if out:
            prev_text = out[-1]["text"]
            text = current["text"]
            if text == prev_text:
                continue
            if prev_text and text.startswith(prev_text + " "):
                suffix = text[len(prev_text):].strip()
                if not suffix:
                    continue
                current["text"] = suffix
            elif prev_text and text.startswith(prev_text):
                suffix = text[len(prev_text):].strip()
                if not suffix:
                    continue
                current["text"] = suffix
        out.append(current)
    return out


def transcript_timed_hash(records: list[dict]) -> str:
    """Framed ``transcript_timed:v1`` digest per WF-07 section 1.2.

    Payload: one CJ-1 object per record (exactly ``start_ms``, ``end_ms``,
    ``speaker``, ``text``; text NT-1-canonicalised), LF-joined, no
    trailing LF. Digest: SHA256(label || 0x00 || payload), 64 lowercase hex.
    """
    lines = []
    for record in records:
        start, end = record.get("start_ms"), record.get("end_ms")
        if isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int) or not isinstance(end, int):
            raise ValueError("start_ms and end_ms must be integers")
        if start < 0 or end < start:
            raise ValueError("record timestamps must satisfy 0 <= start_ms <= end_ms")
        speaker = record.get("speaker")
        if speaker is not None and not isinstance(speaker, str):
            raise ValueError("speaker must be a string or null")
        lines.append(cj1_dumps({
            "start_ms": start,
            "end_ms": end,
            "speaker": speaker,
            "text": nt1_lite(record.get("text", "")),
        }))
    payload = "\n".join(lines).encode("utf-8")
    return hashlib.sha256(b"transcript_timed:v1\x00" + payload).hexdigest()
