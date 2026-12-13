"""Emit one WF-04 manifest per video (WF-10 section 1 mapping table).

``content_hash`` is SHA-256 with basis ``original_file`` over the exact
media bytes. ``natural_key`` is the WF-07 ``|``-joined rule.
``storage_roles`` carries roles only, never host paths; ``artifact_path``
from the queue record never enters the emitted manifest.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import unquote as _unquote_once, urlparse, urlunparse


def _fully_unquote(value: str) -> str:
    for _ in range(len(value) + 1):
        decoded = _unquote_once(value)
        if decoded == value:
            break
        value = decoded
    return value


# All checks below decode repeatedly: %252Fhome... must not bypass.
unquote = _fully_unquote

BOUNDARY_CLASSES = frozenset({"personal", "household", "professional", "institutional", "public"})
FAILURE_STATES = frozenset({"pending", "accepted", "quarantined", "rejected"})
DUPLICATE_POLICIES = frozenset({"no_op", "new_version"})

# Built-in extension->MIME table: host mimetypes databases vary between
# machines, so manifest output must never depend on them (determinism).
_MIME_BY_EXTENSION = {
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".srt": "application/x-subrip",
    ".vtt": "text/vtt",
    ".ass": "text/x-ssa",
}


def _deterministic_mime_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    return _MIME_BY_EXTENSION.get(suffix, "application/octet-stream")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_PROVENANCE_REF = re.compile(r"^[A-Za-z0-9:_\.\-|/]+$")
_REASON_CODE = re.compile(r"^[a-z][a-z0-9_]*$")
_WHITESPACE_OR_CONTROL = re.compile(r"[\s\x00-\x1f\x7f]")

# Storage roles travel between profiles; paths do not (WF-04 example values).
DEFAULT_STORAGE_ROLES = {
    "source_drop": "source-drop",
    "archive_destination": "archive",
    "export_destination": "export",
}

_YT_PATTERNS = (
    re.compile(r"youtube(?:-nocookie)?\.com/watch\?.*\bv=([\w-]{6,})"),
    re.compile(r"youtu\.be/([\w-]{6,})"),
    re.compile(r"youtube(?:-nocookie)?\.com/(?:shorts|embed|live|v)/([\w-]{6,})"),
)
_VIMEO = re.compile(r"vimeo\.com/(?:channels/[^/]+/)?(\d+)")


_CRED_ASSIGNMENT = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\b\s*[:=]"
)


def canonical_url(url: str) -> str:
    """Canonical URL: scheme://host/path only.

    Lowercases scheme and host, and strips userinfo credentials, ALL
    query params, params and fragment, so tokens or passwords in a URL
    never enter the emitted manifest or natural key.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"source.external_id: canonical_url requires an http/https scheme, got {parsed.scheme!r}"
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError(
            "source.external_id: canonical_url requires a non-empty host"
        )
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError(
            "source.external_id: canonical_url requires a valid port"
        ) from error
    netloc = f"{host}:{port}" if port else host
    if _CRED_ASSIGNMENT.search(parsed.path) or _CRED_ASSIGNMENT.search(unquote(parsed.path)):
        raise ValueError(
            "source.external_id: canonical URL path must not contain credentials or tokens"
        )
    if "://" in parsed.path or "://" in unquote(parsed.path) or ("@" in unquote(parsed.netloc) and "@" not in parsed.netloc) or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", unquote(parsed.path)):
        raise ValueError(
            "source.external_id: canonical URL path must not embed another URL or host path"
        )
    if re.search(r"/{2,}(?:[^/\\\n]+/)+", parsed.path):
        raise ValueError(
            "source.external_id: canonical URL path must not contain embedded host paths"
        )
    if re.search(r"(?i)%2f|%5c", parsed.path) and (
        re.search(r"/(?:[^/\\\n]+/)+", unquote(parsed.path)) or "\\" in unquote(parsed.path)
    ):
        raise ValueError(
            "source.external_id: canonical URL path must not contain encoded host paths"
        )
    return urlunparse((scheme, netloc, parsed.path, "", "", ""))


def derive_external_id(queue_record: Mapping) -> str:
    """Platform id where the queue URL carries one, else the canonical URL."""
    url = None
    videos = queue_record.get("videos")
    if isinstance(videos, list) and videos and isinstance(videos[0], Mapping):
        url = videos[0].get("url")
    if not isinstance(url, str) or not url:
        url = queue_record.get("source_url")
    if not isinstance(url, str) or not url:
        raise ValueError("source_url: queue record carries no usable URL")
    scheme = urlparse(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"source.external_id: derivation requires an http/https URL, got {scheme!r}"
        )
    # Host-gated platform extraction (GGA round 7): patterns run only when
    # the parsed hostname is the platform host, never as a substring search
    # over the whole URL (a platform-looking string in a query of another
    # host cannot supply the external_id).
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    video_id: str | None = None
    if host == "youtu.be":
        segment = parsed.path.strip("/").split("/")[0] if parsed.path.strip("/") else ""
        if re.fullmatch(r"[\w-]{6,}", segment):
            video_id = segment
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com",
                  "youtube-nocookie.com", "www.youtube-nocookie.com"):
        from urllib.parse import parse_qs
        if parsed.path == "/watch":
            values = parse_qs(parsed.query).get("v") or []
            if values and re.fullmatch(r"[\w-]{6,}", values[0]):
                video_id = values[0]
        else:
            match = re.match(r"/(?:shorts|embed|live|v)/([\w-]{6,})", parsed.path)
            if match:
                video_id = match[1]
    elif host in ("vimeo.com", "www.vimeo.com"):
        match = re.search(r"(?:channels/[^/]+/)?(\d+)", parsed.path)
        if match:
            video_id = match[1]
    if video_id:
        return video_id
    return canonical_url(url)


def _read_media(media: bytes | bytearray | str | Path) -> tuple[bytes, str | None]:
    if isinstance(media, (bytes, bytearray)):
        return bytes(media), None
    path = Path(media)
    return path.read_bytes(), path.name


def _clean_original_filename(candidate: object) -> str:
    if not isinstance(candidate, str) or not candidate:
        return ""
    # Split on both separators: Path on POSIX treats '\\' as a regular
    # character, so Windows paths would otherwise leak verbatim.
    basename = re.split(r"[/\\]", unquote(candidate))[-1]
    basename = re.split(r"[?#]", basename)[0]
    cleaned = basename.strip(" \t\r\n.")
    cleaned = re.sub(r'(?i)\b(Bearer|Basic)\s+[^\s"\']+', r'\1 redacted', cleaned)
    cleaned = re.sub(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:s|Id|ID)?\s*[:=]\s*[^\s\"']+", r"\1=redacted", cleaned)
    return _CRED_ASSIGNMENT.sub(lambda m: f"{m.group(1)}=redacted", cleaned)


def _original_filename(queue_record: Mapping, path_name: str | None, media: bytes) -> str:
    videos = queue_record.get("videos")
    if isinstance(videos, list) and videos and isinstance(videos[0], Mapping):
        artifact = videos[0].get("artifact_path")
        cleaned = _clean_original_filename(artifact)
        if cleaned:
            return cleaned
    cleaned = _clean_original_filename(path_name)
    if cleaned:
        return cleaned
    _url_candidate = videos[0].get("url") if isinstance(videos, list) and videos and isinstance(videos[0], Mapping) else None
    if not isinstance(_url_candidate, str) or not _url_candidate:
        _url_candidate = queue_record.get("source_url")
    cleaned = _clean_original_filename(_url_candidate)
    if cleaned:
        return cleaned
    raise ValueError("source.original_filename: cannot derive a basename from the queue record")


def _check_component(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "|" in value:
        raise ValueError(f"{field}: must be a non-empty string without '|'")
    return value


def _validate_provenance_ref(value: object) -> None:
    if (
        not isinstance(value, str)
        or value.startswith("/")
        or re.match(r"[A-Za-z]:[/\\]", value)
        or "://" in value
        or ":/" in value
        or "//" in value
        or "//" in unquote(value)
        or "\\" in value
        or ".." in re.split(r"[/:]", value)
        or not _PROVENANCE_REF.match(value)
    ):
        raise ValueError(
            "provenance_ref: must be an identifier/URN-like token using only letters, digits "
            "and : _ - . | / , without a leading '/', '://', '..' segments or backslash"
        )


def _check_component_strict(value: object, field: str) -> str:
    # Stricter than _check_component for system/tenant components: they are
    # identity tokens, never paths or URLs. external_id keeps the lenient
    # check above because canonical URLs legitimately contain '://'.
    _check_component(value, field)
    assert isinstance(value, str)
    if (
        "/" in value
        or "/" in unquote(value)
        or "\\" in unquote(value)
        or re.match(r"[A-Za-z]:[/\\]", value)
        or "\\" in value
        or "://" in value
        or _WHITESPACE_OR_CONTROL.search(value)
        or ".." in re.split(r"[/\\]", value)
    ):
        raise ValueError(
            f"{field}: must be a token without a leading '/', backslash, "
            "'..' segments, '://' or whitespace/control characters"
        )
    return value


def emit_wf04_manifest(
    queue_record: Mapping,
    media_bytes_or_path: bytes | bytearray | str | Path,
    *,
    boundary_class: str,
    provenance_ref: str,
    acquisition_system: str,
    failure_state: str = "accepted",
    failure_reason_code: str | None = None,
    received_at: str | None = None,
    storage_roles: Mapping | None = None,
) -> dict:
    """Build and self-validate one WF-04 manifest for one video's exact bytes.

    ``received_at`` is required; it is never derived from the clock or
    from the queue record inside this function.
    """
    if not isinstance(received_at, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", received_at.strip()
    ):
        raise ValueError("received_at: required explicit RFC 3339 timestamp")
    try:
        datetime.fromisoformat(received_at.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("received_at: required explicit RFC 3339 timestamp") from None
    _check_component_strict(boundary_class, "tenant_boundary_class")
    if boundary_class not in BOUNDARY_CLASSES:
        raise ValueError(f"tenant_boundary_class: {boundary_class!r} is not a WF-04 boundary class")
    if failure_state not in FAILURE_STATES:
        raise ValueError(f"failure_state.state: {failure_state!r} is not in the WF-04 vocabulary")
    if failure_state in ("quarantined", "rejected") and not failure_reason_code:
        raise ValueError("failure_state.reason_code: required when quarantined or rejected")
    if failure_reason_code is not None and (
        not isinstance(failure_reason_code, str) or not _REASON_CODE.match(failure_reason_code)
    ):
        raise ValueError(
            "failure_state.reason_code: must be a token matching ^[a-z][a-z0-9_]*$ "
            "(lowercase letters, digits, underscore; starting with a letter)"
        )
    if not isinstance(provenance_ref, str) or not (1 <= len(provenance_ref) <= 2048):
        raise ValueError("provenance_ref: must be 1-2048 characters")
    _validate_provenance_ref(provenance_ref)
    if not isinstance(queue_record, Mapping):
        raise ValueError("queue_record: must be a mapping")

    media, path_name = _read_media(media_bytes_or_path)
    external_id = _check_component(derive_external_id(queue_record), "source.external_id")
    system = _check_component_strict(acquisition_system, "source.system")
    filename = _original_filename(queue_record, path_name, media)
    mime_type = _deterministic_mime_type(filename)

    failure: dict = {"state": failure_state}
    if failure_reason_code:
        failure["reason_code"] = failure_reason_code

    manifest = {
        "contract_version": "1.0.0",
        "tenant_boundary_class": boundary_class,
        "source_kind": "video",
        "source": {
            "system": system,
            "external_id": external_id,
            "original_filename": filename,
            "mime_type": mime_type,
            "size_bytes": len(media),
        },
        "content_hash": {
            "algorithm": "sha256",
            "value": hashlib.sha256(media).hexdigest(),
            "basis": "original_file",
        },
        "storage_roles": dict(storage_roles) if storage_roles is not None else dict(DEFAULT_STORAGE_ROLES),
        "idempotency": {
            "natural_key": f"{boundary_class}|{system}|{external_id}",
            "duplicate_policy": "no_op",
        },
        "provenance_ref": provenance_ref,
        "failure_state": failure,
        "received_at": received_at,
    }
    validate_wf04_manifest(manifest)
    return _sorted_deep(manifest)


def _sorted_deep(value: object) -> object:
    # Deterministic key order at every level, so plain json.dumps output
    # is sorted-key canonical without requiring sort_keys=True.
    if isinstance(value, Mapping):
        return {k: _sorted_deep(value[k]) for k in sorted(value, key=str)}
    if isinstance(value, list):
        return [_sorted_deep(item) for item in value]
    return value


def _scan_forbidden(value: object, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key == "artifact_path":
                raise ValueError(f"{path}.artifact_path: host paths must not enter a WF-04 manifest")
            if isinstance(key, str):
                # Keys are metadata too: a path-shaped key must not pass.
                _scan_forbidden(key, f"{path} (key)" if path else "(key)")
            _scan_forbidden(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_forbidden(item, f"{path}[{index}]")
    elif isinstance(value, str):
        # Leading absolute paths and embedded absolute paths anywhere in a
        # string value (e.g. source_kind="video /home/alice/clip.mp4").
        # Separator before the path excludes ':' so https:// URLs pass.
        _dec = value
        for _ in range(len(value) + 1):
            _once = unquote(_dec)
            if _once == _dec:
                break
            _dec = _once
        _layer = value
        _enc_sep = False
        for _ in range(len(value) + 1):
            if re.search(r"(?i)%2f|%5c", _layer):
                _enc_sep = True
                break
            _next = _unquote_once(_layer)
            if _next == _layer:
                break
            _layer = _next
        if (
            value.startswith(("/", "\\"))
            or _dec.startswith(("/", "\\"))
            or re.search(r"(?i)\bfile\s*://", value)
            or re.search(r"(?i)\bfile\s*://", _dec)
            or (_enc_sep and re.search(r"(?:[^/\\\s]+/)+[^/\\\s]*", _dec))
            or re.search(r"[A-Za-z][A-Za-z0-9+.\-]*:[^/\s\"']{1,64}//(?:[^/\s\"']+/)+", _dec)
            or re.search(r"://[^/\s\"']+/{2,}(?:[^/\\\n]+/)+", _dec)
            or re.search(r"(?<![\s:\"'(])/{2,}(?:[^/\\\n]+/)+", _dec)
            or re.match(r"[A-Za-z]:[/\\]", _dec)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])[A-Za-z]:\\", _dec)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])[A-Za-z]:/(?!/)", _dec)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])/(?:[^/\\\n]+/)+", _dec)
            or re.search(r"(?:^|[\s=\"'\[(,;|])/[A-Za-z0-9._\-]+(?:$|[\s\"'\])},;|])", _dec)
            or re.match(r"[A-Za-z]:[/\\]", value)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])/(?:[^/\\\n]+/)+", value)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])[A-Za-z]:\\", value)
            or re.search(r"(?:^|[\s=\"'\[(,;|):])[A-Za-z]:/(?!/)", value)
            or _CRED_ASSIGNMENT.search(value)
            or _CRED_ASSIGNMENT.search(_dec)
            or re.search(r"[^/\s]+:[^/\s@]+@", value)
            or re.search(r"[^/\s]+:[^/\s@]+@", _dec)
            or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", value)
            or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", _dec)
        ):
            raise ValueError(f"{path}: absolute host paths must not enter a WF-04 manifest")


def validate_wf04_manifest(manifest: object) -> None:
    """Light self-validation; raises ValueError naming the offending fields."""
    if not isinstance(manifest, Mapping):
        raise ValueError("manifest: must be a JSON object")
    _scan_forbidden(manifest, "")
    required = (
        "contract_version", "tenant_boundary_class", "source_kind", "source",
        "content_hash", "storage_roles", "idempotency", "provenance_ref",
        "failure_state", "received_at",
    )
    missing = [key for key in required if key not in manifest]
    if missing:
        raise ValueError(f"missing required field(s): {', '.join(missing)}")
    unknown = [str(key) for key in manifest if key not in required]
    if unknown:
        raise ValueError(f"unknown field(s) (closed schema): {', '.join(sorted(unknown))}")
    _received_at = manifest["received_at"]
    if not isinstance(_received_at, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", _received_at.strip()
    ):
        raise ValueError("received_at: required explicit RFC 3339 timestamp")
    try:
        datetime.fromisoformat(_received_at.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("received_at: required explicit RFC 3339 timestamp") from None

    source = manifest["source"]
    if not isinstance(source, Mapping):
        raise ValueError("source: must be an object")
    for key in ("system", "external_id", "original_filename", "mime_type", "size_bytes"):
        if key not in source:
            raise ValueError(f"source.{key}: required")
    _unknown_source = [str(key) for key in source if key not in ("system", "external_id", "original_filename", "mime_type", "size_bytes")]
    if _unknown_source:
        raise ValueError(f"unknown source field(s) (closed schema): {', '.join(sorted(_unknown_source))}")
    for _nested_field, _allowed_keys in (
        ("content_hash", {"algorithm", "value", "basis"}),
        ("idempotency", {"natural_key", "duplicate_policy"}),
        ("failure_state", {"state", "reason_code"}),
    ):
        _nested = manifest.get(_nested_field)
        if isinstance(_nested, Mapping):
            _unknown_nested = [str(k) for k in _nested if k not in _allowed_keys]
            if _unknown_nested:
                raise ValueError(
                    f"unknown {_nested_field} field(s) (closed schema): {', '.join(sorted(_unknown_nested))}"
                )
    _size_bytes = source["size_bytes"]
    if isinstance(_size_bytes, bool) or not isinstance(_size_bytes, int) or _size_bytes < 0:
        raise ValueError("source.size_bytes: must be a non-negative integer")
    _check_component_strict(manifest["tenant_boundary_class"], "tenant_boundary_class")
    _validate_provenance_ref(manifest.get("provenance_ref"))
    _check_component_strict(source["system"], "source.system")
    _ext = source["external_id"]
    if not isinstance(_ext, str) or not _ext:
        raise ValueError("source.external_id: must be a non-empty string")
    if isinstance(_ext, str) and "/" in _ext and not re.match(r"https?://", _ext):
        raise ValueError("source.external_id: must not embed a host path (only http/https URLs may contain '/')")
    if isinstance(_ext, str) and ("\\" in _ext or re.match(r"[A-Za-z]:[/\\]", _ext)):
        raise ValueError("source.external_id: must not be a host path")
    if isinstance(_ext, str) and re.match(r"https?://", _ext):
        # Supplied manifests must already be in canonical form: no
        # userinfo, query or fragment credentials hiding in the URL.
        if canonical_url(_ext) != _ext:
            raise ValueError(
                "source.external_id: URL must be canonical "
                "(scheme://host/path, no credentials, query or fragment)"
            )
    _orig = source["original_filename"]
    if (
        not isinstance(_orig, str)
        or not _orig
        or "/" in _orig
        or "\\" in _orig
        or "/" in unquote(_orig)
        or "\\" in unquote(_orig)
        or re.match(r"[A-Za-z]:[/\\]", _orig)
        or re.match(r"[A-Za-z]:[/\\]", unquote(_orig))
    ):
        raise ValueError("source.original_filename: must be a basename, never a host path")

    content_hash = manifest["content_hash"]
    if not isinstance(content_hash, Mapping):
        raise ValueError("content_hash: must be an object")
    if content_hash.get("algorithm") != "sha256":
        raise ValueError("content_hash.algorithm: must be sha256")
    if content_hash.get("basis") != "original_file":
        raise ValueError("content_hash.basis: must be original_file for video sources")
    if not isinstance(content_hash.get("value"), str) or not _HEX64.match(content_hash["value"]):
        raise ValueError("content_hash.value: must be 64 lowercase hex characters")

    idempotency = manifest["idempotency"]
    if not isinstance(idempotency, Mapping):
        raise ValueError("idempotency: must be an object")
    natural_key = idempotency.get("natural_key")
    expected = f"{manifest['tenant_boundary_class']}|{source.get('system')}|{source.get('external_id')}"
    if natural_key != expected or len(str(natural_key).split("|")) != 3:
        raise ValueError("idempotency.natural_key: must be tenant_boundary_class|source.system|source.external_id")
    if idempotency.get("duplicate_policy") not in DUPLICATE_POLICIES:
        raise ValueError("idempotency.duplicate_policy: must be no_op or new_version")

    roles = manifest["storage_roles"]
    if not isinstance(roles, Mapping) or not roles:
        raise ValueError("storage_roles: must be a non-empty object of roles")
    for key, value in roles.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
            raise ValueError(f"storage_roles: key {key!r} must be a role token, never a host path")
        if re.search(r"(?i)(?:^|_)(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|auth|cookie|session)(?:_|$)", key):
            raise ValueError(f"storage_roles: key {key!r} must not be a credential name")
        if not isinstance(value, str) or "/" in value or "\\" in value or "/" in unquote(value) or "\\" in unquote(value) or value.startswith("~") or _CRED_ASSIGNMENT.search(key) or _CRED_ASSIGNMENT.search(value) or _CRED_ASSIGNMENT.search(unquote(value)):
            raise ValueError(f"storage_roles.{key}: must be a role name, never a host path")

    failure = manifest["failure_state"]
    if not isinstance(failure, Mapping) or failure.get("state") not in FAILURE_STATES:
        raise ValueError("failure_state.state: must be pending, accepted, quarantined or rejected")
    if failure.get("state") in ("quarantined", "rejected") and not failure.get("reason_code"):
        raise ValueError("failure_state.reason_code: required when quarantined or rejected")
    if "reason_code" in failure and (
        not isinstance(failure["reason_code"], str) or not _REASON_CODE.match(failure["reason_code"])
    ):
        raise ValueError("failure_state.reason_code: must be a token matching ^[a-z][a-z0-9_]*$")
