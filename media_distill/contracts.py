"""Generic versioned data contracts for multi-creator distillation (MD-02).

Small dict schemas validated with plain functions: no database, no new
dependencies. Source identity is (platform, platform_id); playlist
membership and ordering are separate records, so one source can belong to
many courses and be processed once per content/configuration fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import re

SCHEMA_VERSION = 1
RENDERER_VERSION = "course-notes-2"

PLATFORMS = frozenset({"youtube", "vimeo", "local"})

# Resumable stage model (MD-08) plus terminal/problem states. A catalog
# entry is never deleted because a stage failed: it stays with its state.
PROCESSING_STAGES = (
    "discovered",
    "authorized",
    "acquired",
    "transcribed",
    "normalized",
    "distilled",
    "verified",
    "publication_approved",
    "published",
)
SOURCE_STATES = frozenset(PROCESSING_STAGES) | {
    "pending_transcription",
    "failed",
    "blocked",
    "unavailable",
    "deleted",
}

TRANSCRIPT_ORIGINS = frozenset({"downloaded", "asr", "none"})

EVIDENCE_KINDS = frozenset({
    "spoken",
    "captions",
    "asr",
    "visual",
    "visual-frame",
    "contact-sheet",
    "ocr",
    "repository_code",
    "official_docs",
    "inference",
})

# Evidence kinds that are source material created by/from the creator
# (captions, ASR of their audio, their on-screen frames/OCR). Official docs
# and repository code can support a *documentation* attribution, never a
# creator attribution on their own.
CREATOR_SOURCE_KINDS = frozenset({"spoken", "captions", "asr", "visual", "visual-frame", "ocr"})
DOCUMENTATION_KINDS = frozenset({"official_docs", "repository_code"})
VERIFICATION_STATUSES = frozenset({"unverified", "pending", "verified", "rejected"})

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_HASH = re.compile(r"^[0-9a-f]{64}$")


def source_key(platform: str, platform_id: str) -> str:
    return f"{platform}:{platform_id}"


def source_entry(
    platform: str,
    platform_id: str,
    title: str,
    url: str,
    *,
    source_url: str,
    topic: str | None = None,
    state: str = "discovered",
    transcript_origin: str = "none",
) -> dict:
    entry: dict = {
        "id": platform_id,
        "platform": platform,
        "platform_id": platform_id,
        "key": source_key(platform, platform_id),
        "title": title,
        "url": url,
        "source": source_url,
        "state": state,
        "transcript_origin": transcript_origin,
        "evidence_status": "metadata-verified",
    }
    if topic is not None:
        entry["topic"] = topic
    return entry


def _require_str(errors: list[str], entry: dict, field: str) -> None:
    value = entry.get(field)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"missing_or_empty:{field}")


def validate_source_entry(entry: object) -> list[str]:
    if not isinstance(entry, dict):
        return ["entry_not_object"]
    errors: list[str] = []
    for field in ("id", "platform", "platform_id", "title", "url", "state"):
        _require_str(errors, entry, field)
    if errors:
        return errors
    if entry["platform"] not in PLATFORMS:
        errors.append("unknown_platform")
    if entry["state"] not in SOURCE_STATES:
        errors.append("unknown_state")
    origin = entry.get("transcript_origin", "none")
    if origin not in TRANSCRIPT_ORIGINS:
        errors.append("unknown_transcript_origin")
    # Attempt state may regress (pending/failed) while last-successful
    # artifact fields are preserved; that pairing is valid only when a
    # last-successful hash is recorded.
    if origin != "none" and entry["state"] in ("discovered", "pending_transcription") and not entry.get("last_success_transcript_hash"):
        errors.append("origin_without_transcript")
    for field in ("transcript_hash", "artifact_hash"):
        value = entry.get(field)
        if value is not None and not (isinstance(value, str) and _HASH.match(value)):
            errors.append(f"invalid_{field}")
    return errors


def validate_membership(membership: object) -> list[str]:
    if not isinstance(membership, dict):
        return ["membership_not_object"]
    errors: list[str] = []
    for field in ("course_id", "source_key"):
        _require_str(errors, membership, field)
    if errors:
        return errors
    if not _SLUG.match(membership["course_id"]):
        errors.append("invalid_course_id")
    if ":" not in membership["source_key"]:
        errors.append("invalid_source_key")
    position = membership.get("position")
    if position is not None and not (isinstance(position, int) and position >= 1):
        errors.append("invalid_position")
    return errors


def validate_creator(creator: object) -> list[str]:
    if not isinstance(creator, dict):
        return ["creator_not_object"]
    errors: list[str] = []
    _require_str(errors, creator, "id")
    _require_str(errors, creator, "name")
    if errors:
        return errors
    if not _SLUG.match(creator["id"]):
        errors.append("invalid_creator_id")
    if creator.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        errors.append("unsupported_schema_version")
    return errors


def validate_course(course: object) -> list[str]:
    if not isinstance(course, dict):
        return ["course_not_object"]
    errors: list[str] = []
    for field in ("id", "creator_id"):
        _require_str(errors, course, field)
    if errors:
        return errors
    if not _SLUG.match(course["id"]):
        errors.append("invalid_course_id")
    if course.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        errors.append("unsupported_schema_version")
    return errors


def processing_fingerprint(*, source_key: str, artifact_hash: str = "", language: str = "",
                         asr_model: str = "", origin: str = "", config_fingerprint: str = "",
                         adapter_version: str = "", renderer_version: str = RENDERER_VERSION,
                         schema_version: int = SCHEMA_VERSION) -> str:
    """Full SHA-256 over every input that changes processing output."""
    payload = {
        "source_key": source_key,
        "artifact_hash": artifact_hash,
        "language": language,
        "asr_model": asr_model,
        "origin": origin,
        "config_fingerprint": config_fingerprint,
        "adapter_version": adapter_version,
        "renderer_version": renderer_version,
        "schema_version": schema_version,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _int_ms(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def stage_staleness(entry: dict, current: dict | None = None) -> list[str]:
    """Stages (MD-08) whose inputs no longer match `current`, propagated
    forward: once a stage is stale, every later stage is stale too because
    its output was derived from the changed input. Only fields present in
    both entry and current are compared; missing fields never mark stale.
    Returns [] when nothing comparable changed."""
    cur = current or {}
    checks = {
        "acquired": (("artifact_hash", "artifact_hash"), ("source_hash", "artifact_hash")),
        "transcribed": (("transcript_hash", "transcript_hash"), ("transcript_origin", "origin")),
        "normalized": (("schema_version", "schema_version"),),
        "distilled": (("config_fingerprint", "config_fingerprint"), ("renderer_version", "renderer_version")),
        "verified": (("reviewer_status", "reviewer_status"),),
    }
    first: int | None = None
    for idx, stage in enumerate(PROCESSING_STAGES):
        for entry_key, cur_key in checks.get(stage, ()):
            if entry.get(entry_key) is not None and cur.get(cur_key) is not None and entry[entry_key] != cur[cur_key]:
                first = idx
                break
        if first is not None:
            break
    return list(PROCESSING_STAGES[first:]) if first is not None else []


def validate_evidence(evidence: object) -> list[str]:
    if not isinstance(evidence, dict):
        return ["evidence_not_object"]
    errors: list[str] = []
    _require_str(errors, evidence, "source_key")
    if isinstance(evidence.get("source_key"), str) and ":" not in evidence["source_key"]:
        errors.append("invalid_source_key")
    if evidence.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        errors.append("unsupported_schema_version")
    evidence_id = evidence.get("evidence_id")
    if evidence_id is not None and not (isinstance(evidence_id, str) and _HASH.match(evidence_id)):
        errors.append("invalid_evidence_id")
    kind = evidence.get("kind")
    if kind not in EVIDENCE_KINDS:
        errors.append("unknown_evidence_kind")
    for field in ("start_ms", "end_ms"):
        if field in evidence and evidence[field] is not None and not _int_ms(evidence[field]):
            errors.append(f"invalid_{field}")
    start, end = evidence.get("start_ms"), evidence.get("end_ms")
    if _int_ms(start) and _int_ms(end) and end < start:
        errors.append("end_before_start")
    artifact_hash = evidence.get("artifact_sha256")
    if artifact_hash is not None and not (isinstance(artifact_hash, str) and _HASH.match(artifact_hash)):
        errors.append("invalid_artifact_sha256")
    status = evidence.get("verification_status")
    if status is not None and status not in VERIFICATION_STATUSES:
        errors.append("unknown_verification_status")
    if status == "verified" and not (isinstance(artifact_hash, str) and _HASH.match(artifact_hash)):
        errors.append("verified_without_artifact_hash")
    if kind in CREATOR_SOURCE_KINDS and artifact_hash is None:
        errors.append("missing_artifact_sha256")
    return errors


CLAIM_ATTRIBUTIONS = frozenset({"creator", "inference", "documentation", "source"})


def validate_claim(claim: object, evidence_index: dict) -> list[str]:
    """A claim must cite evidence; inference must never masquerade as creator."""
    if not isinstance(claim, dict):
        return ["claim_not_object"]
    errors: list[str] = []
    _require_str(errors, claim, "text")
    ids = claim.get("evidence_ids")
    if not isinstance(ids, list) or not ids:
        errors.append("missing_evidence_ids")
        ids = []
    cited_kinds: list[str] = []
    for cid in ids:
        if not isinstance(cid, str) or not cid:
            errors.append("invalid_evidence_id")
            continue
        entry = evidence_index.get(cid)
        if entry is None:
            errors.append(f"unknown_evidence:{cid}")
        else:
            if validate_evidence(entry):
                errors.append(f"invalid_evidence:{cid}")
            cited_kinds.append(str(entry.get("kind")))
    attribution = claim.get("attribution", "creator")
    if attribution not in CLAIM_ATTRIBUTIONS:
        errors.append("unknown_attribution")
    elif attribution == "inference" and claim.get("inference") is not True:
        errors.append("inference_flag_required")
    elif attribution == "creator" and cited_kinds and not any(k in CREATOR_SOURCE_KINDS for k in cited_kinds):
        errors.append("creator_attribution_without_source")
    elif attribution == "documentation" and cited_kinds and not any(k in DOCUMENTATION_KINDS for k in cited_kinds):
        errors.append("documentation_without_documentation_source")
    elif attribution == "source" and cited_kinds and all(k == "inference" for k in cited_kinds):
        errors.append("source_attribution_without_source")
    return errors
