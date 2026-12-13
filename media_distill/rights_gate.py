"""Authorized-acquisition rights gate (WF-10 section 6).

Hard rule: no enqueue or download without a complete gate record that
validates. A missing gate record is denied by default (``gate_missing``);
callers that accept a gate record MUST call :func:`validate_gate` (or
:func:`check_enqueue`) before submitting and refuse on deny.
This module only validates; it never infers permission.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import unquote, urlparse, urlunparse
from datetime import datetime, timezone

RIGHTS_BASES = frozenset(
    {"own_or_controlled", "uploader_written_consent", "creative_commons", "public_domain"}
)
PLATFORM_TERMS_STATUSES = frozenset({"compatible", "incompatible", "unknown"})
INTENDED_USES = frozenset({"private", "internal", "publication"})
# Canonical exception flag name; the alias is accepted for producers that
# already emitted the longer name. Normalized output uses the canonical one.
EXCEPTION_FLAGS = ("own_or_controlled_exception", "platform_terms_unknown_exception")


_RFC3339_SHAPE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _fully_unquote(value: str) -> str:
    # Decode until stable (bounded): a fixed small count lets deeply
    # percent-encoded paths (e.g. six layers) slip past _embedded_path.
    for _ in range(len(value) + 1):
        decoded = unquote(value)
        if decoded == value:
            break
        value = decoded
    return value


def _embedded_path(value: str) -> bool:
    # Absolute path embedded anywhere in a token field (after whitespace
    # or separators), incl. Windows drive/UNC forms. Percent-encoded
    # forms (%2Fhome%2F...) decode to the same paths: check both.
    return any(
        re.search(r"(?:^|[^A-Za-z0-9_])/(?:[^/\\\n]+/)+", candidate)
        or re.search(r"(?:^|[^A-Za-z0-9_])/[A-Za-z0-9._\-]+(?:$|[^A-Za-z0-9._\-/])", candidate)
        or re.search(r":/(?:[^/\\\n]+/)+", candidate)
        or re.search(r"[A-Za-z]:[/\\]", candidate)
        or re.search(r"[^/\s]+:[^/\s@]+@", candidate)
        or "://" in candidate
        or "\\" in candidate
        for candidate in (value, _fully_unquote(value))
    )


def _parse_rfc3339(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if not _RFC3339_SHAPE.match(text):
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _coerce_now(now: object) -> datetime:
    if isinstance(now, datetime):
        if now.tzinfo is None:
            # Naive datetimes are ambiguous: refuse rather than silently
            # assuming UTC, which could approve an expired gate.
            raise ValueError("now must be timezone-aware (naive datetime refused)")
        return now.astimezone(timezone.utc)
    parsed = _parse_rfc3339(now)
    if parsed is None:
        raise ValueError("now must be a timezone-aware datetime or RFC 3339 string")
    return parsed


def validate_gate(record: object, now: object) -> tuple[bool, list[str], dict]:
    """Validate a gate record. Return ``(ok, reason_codes, normalized)``.

    Deny on: missing/invalid ``rights_basis``; ``platform_terms_status``
    incompatible, missing/invalid, or unknown without the explicit
    own-or-controlled exception flag; CC without ``licence_id``; expired
    ``expires_at`` (on or after it); missing required fields; invalid
    timestamps; invalid ``intended_use``.
    """
    moment = _coerce_now(now)
    if not isinstance(record, Mapping):
        return False, ["gate_record_missing_or_invalid"], {}

    reasons: list[str] = []
    # Normalized output carries ONLY known gate fields (allowlist copy):
    # unvalidated extra fields from the input record never propagate.
    _KNOWN_FIELDS = (
        "source_url", "rights_basis", "rights_evidence_ref", "platform_terms_status",
        "consent_recorded_at", "actor_role", "intended_use", "licence_id", "expires_at",
    )
    # Copy string values only: a non-string field (object/list carrying a
    # token or host path) must never reach the normalized record.
    normalized = {k: record[k] for k in _KNOWN_FIELDS if isinstance(record.get(k), str)}
    _src = normalized.get("source_url")
    if isinstance(_src, str):
        # Strip userinfo/query/fragment so credentials/tokens never enter
        # the normalized record (scheme://host/path only). Non-http(s) or
        # hostless/malformed URLs (bad port) deny, never raise.
        _parsed = None
        _url_ok = True
        try:
            _parsed = urlparse(_src)
            _port = _parsed.port
        except ValueError:
            _port = None
            _url_ok = False
            reasons.append("invalid_source_url")
        _decoded_path = _fully_unquote(_parsed.path) if _parsed else ""
        _encoded_sep = False
        if _parsed:
            _layer = _parsed.path
            for _ in range(len(_layer) + 1):
                if re.search(r"(?i)%2f|%5c", _layer):
                    _encoded_sep = True
                    break
                _next = unquote(_layer)
                if _next == _layer:
                    break
                _layer = _next
        if _parsed is None or _parsed.scheme.lower() not in ("http", "https") or not _parsed.hostname:
            _url_ok = False
            if "invalid_source_url" not in reasons:
                reasons.append("invalid_source_url")
        elif "://" in _parsed.path or "://" in _fully_unquote(_parsed.path) or ("@" in _fully_unquote(_parsed.netloc) and "@" not in _parsed.netloc) or re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", _fully_unquote(_parsed.path)) or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", _fully_unquote(_parsed.path)) or re.search(r"[^/\s]+:[^/\s@]+@", _fully_unquote(_parsed.path)) or "\\" in _parsed.path or re.search(r"[A-Za-z]:[/\\]", _fully_unquote(_parsed.path)) or (_encoded_sep and (re.search(r"/(?:[^/\\\n]+/)+", _decoded_path) or "\\" in _decoded_path)) or re.search(r"/{2,}(?:[^/\\\n]+/)+", _parsed.path):
            # Embedded second scheme (e.g. .../file:///home/alice/x): the
            # path component itself carries a host reference. An encoded
            # authority (user%3Apass%40host) decodes to userinfo too.
            _url_ok = False
            reasons.append("invalid_source_url")
        if not _url_ok:
            # Never leave the raw (possibly credential-bearing) URL in the
            # normalized record when it could not be canonicalized.
            normalized.pop("source_url", None)
        else:
            _host = _parsed.hostname.lower()
            if ":" in _host:
                _host = f"[{_host}]"
            _netloc = f"{_host}:{_port}" if _port else _host
            normalized["source_url"] = urlunparse((_parsed.scheme.lower(), _netloc, _parsed.path, "", "", ""))

    rights_basis = record.get("rights_basis")
    if rights_basis is None:
        reasons.append("missing_rights_basis")
    elif not isinstance(rights_basis, str):
        reasons.append("invalid_field_type")
        reasons.append("invalid_rights_basis")
    elif rights_basis not in RIGHTS_BASES:
        reasons.append("invalid_rights_basis")
    if rights_basis == "creative_commons":
        licence = record.get("licence_id")
        if not isinstance(licence, str) or not licence.strip():
            reasons.append("licence_id_required_for_creative_commons")
        elif (
            licence.strip().startswith(("/", "\\\\"))
            or re.match(r"[A-Za-z]:[/\\]", licence.strip())
            or "://" in licence
            or "\\" in licence
            or _embedded_path(licence)
        ):
            reasons.append("invalid_licence_id")
            normalized.pop("licence_id", None)
    # licence_id present under any basis must still be a path-free token.
    _lic = record.get("licence_id")
    if rights_basis != "creative_commons" and _lic is not None and not isinstance(_lic, str):
        reasons.append("invalid_licence_id")
        normalized.pop("licence_id", None)
    elif isinstance(_lic, str) and _lic.strip() and rights_basis != "creative_commons":
        if (
            _lic.strip().startswith(("/", "\\"))
            or re.match(r"[A-Za-z]:[/\\]", _lic.strip())
            or "://" in _lic
            or ":/" in _lic
            or "\\" in _lic
            or _embedded_path(_lic)
        ):
            if "invalid_licence_id" not in reasons:
                reasons.append("invalid_licence_id")
            normalized.pop("licence_id", None)

    terms = record.get("platform_terms_status")
    exception = any(record.get(flag) is True for flag in EXCEPTION_FLAGS)
    normalized["own_or_controlled_exception"] = bool(exception)
    if terms is None:
        reasons.append("missing_platform_terms_status")
    elif not isinstance(terms, str):
        reasons.append("invalid_field_type")
        reasons.append("invalid_platform_terms_status")
    elif terms not in PLATFORM_TERMS_STATUSES:
        reasons.append("invalid_platform_terms_status")
    elif terms == "incompatible":
        reasons.append("platform_terms_incompatible")
    elif terms == "unknown":
        if not (exception and rights_basis == "own_or_controlled"):
            reasons.append("platform_terms_unknown")

    for field, code in (
        ("source_url", "missing_source_url"),
        ("rights_evidence_ref", "missing_rights_evidence_ref"),
        ("actor_role", "missing_actor_role"),
    ):
        value = record.get(field)
        if not isinstance(value, str) or not value.strip():
            reasons.append(code)
        elif field in ("rights_evidence_ref", "actor_role") and (
            value.strip().startswith("/")
            or value.strip().startswith("\\")
            or re.match(r"[A-Za-z]:[/\\]", value.strip())
            or "://" in value
            or ":/" in value
            or _embedded_path(value)
        ):
            # Opaque pointer / role token only: absolute host paths and
            # URLs carry personal directory components or credentials and
            # must not enter the gate record.
            reasons.append(f"invalid_{field}")
            normalized.pop(field, None)

    consent = record.get("consent_recorded_at")
    if consent is None:
        reasons.append("missing_consent_recorded_at")
    elif _parse_rfc3339(consent) is None:
        reasons.append("invalid_consent_recorded_at")

    intended_use = record.get("intended_use")
    if intended_use is None:
        reasons.append("missing_intended_use")
    elif not isinstance(intended_use, str):
        reasons.append("invalid_field_type")
        reasons.append("invalid_intended_use")
    elif intended_use not in INTENDED_USES:
        reasons.append("invalid_intended_use")

    expires_at = record.get("expires_at")
    if expires_at is not None:
        expiry = _parse_rfc3339(expires_at)
        if expiry is None:
            reasons.append("invalid_expires_at")
        elif expiry <= moment:
            reasons.append("rights_expired")

    # Final sweep: no normalized string may carry a host path, even when
    # its field-level validation only checked type/format (e.g. a denied
    # record with consent_recorded_at="/home/alice/consent.json").
    for _field, _val in list(normalized.items()):
        if isinstance(_val, str) and (
            _val.startswith(("/", "\\"))
            or re.match(r"[A-Za-z]:[/\\]", _val)
            or re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", _val)
            or re.search(r"(?i)(?:^|[^A-Za-z0-9])(token|secret|password|passwd|api[-_]?key|access[-_]?key|authorization|credential|cookie|session)(?:s|Id|ID)?\b\s*[:=]", _fully_unquote(_val))
            or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", _val)
            or re.search(r"(?i)\b(?:Bearer|Basic)\s+\S+", _fully_unquote(_val))
            or (_field == "rights_basis" and _val not in RIGHTS_BASES)
            or (_field == "platform_terms_status" and _val not in PLATFORM_TERMS_STATUSES)
            or ("://" not in _val and _embedded_path(_val))
        ):
            normalized.pop(_field, None)
            # A popped required field makes the gate incomplete: deny,
            # never authorize with ok=True over a stripped record.
            if _field in ("source_url", "rights_evidence_ref", "actor_role", "rights_basis", "platform_terms_status", "intended_use", "consent_recorded_at", "licence_id"):
                _code = f"invalid_{_field}"
                if _code not in reasons and not any(r.endswith(_field) for r in reasons):
                    reasons.append(_code)
    return not reasons, reasons, normalized


def check_enqueue(record: object, now: object) -> tuple[bool, list[str]]:
    """Validate-first helper for enqueue/submit paths.

    Deny-by-default: when no gate record is supplied at all (``None``)
    this returns ``(False, ["gate_missing"])``; no enqueue/download is
    allowed without a complete gate record. Any supplied record must
    validate.
    """
    if record is None:
        return False, ["gate_missing"]
    ok, reasons, _ = validate_gate(record, now)
    return ok, reasons
