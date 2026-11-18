"""Validation for the documented playlist manifest format."""

from collections.abc import Mapping
from urllib.parse import urlparse


def _valid_url(value: object) -> bool:
    if not isinstance(value, str) or not value or any(char.isspace() for char in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _optional_record_errors(prefix: str, video: Mapping) -> list[str]:
    """Validate the additive Pinchflat and freshness fields, when present."""
    errors: list[str] = []
    for key in (
        "origin",
        "pinchflat_media_id",
        "queue_status",
        "queue_error",
        "artifact_path",
        "artifact_completed_at",
    ):
        if key in video and not isinstance(video[key], str):
            errors.append(f"{prefix}.{key} must be a string")
    if isinstance(video.get("origin"), str) and video["origin"] not in {"declared", "adopted"}:
        errors.append(f"{prefix}.origin must be 'declared' or 'adopted'")
    for key in ("artifact_bytes",):
        if key not in video:
            continue
        value = video[key]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(f"{prefix}.{key} must be a non-negative integer")
    if "platform_subtitles" in video and not isinstance(video["platform_subtitles"], bool):
        errors.append(f"{prefix}.platform_subtitles must be a boolean")
    if "subtitle_paths" in video:
        paths = video["subtitle_paths"]
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            errors.append(f"{prefix}.subtitle_paths must be an array of strings")
    for key in ("stale", "unverified"):
        if key in video and not isinstance(video[key], bool):
            errors.append(f"{prefix}.{key} must be a boolean")
    return errors


def validate_manifest(manifest: object) -> list[str]:
    """Return validation errors for a manifest, or an empty list when valid."""
    errors: list[str] = []
    if not isinstance(manifest, Mapping):
        return ["manifest must be a JSON object"]

    source_url = manifest.get("source_url")
    if not _valid_url(source_url):
        errors.append("source_url must be a valid HTTP(S) URL")

    videos = manifest.get("videos")
    if not isinstance(videos, list) or not videos:
        errors.append("videos must be a non-empty JSON array")
        return errors

    seen_ids: set[str] = set()
    for index, video in enumerate(videos):
        prefix = f"videos[{index}]"
        if not isinstance(video, Mapping):
            errors.append(f"{prefix} must be a JSON object")
            continue

        video_id = video.get("id")
        if not isinstance(video_id, str) or not video_id.strip():
            errors.append(f"{prefix}.id must be a non-empty string")
        elif video_id in seen_ids:
            errors.append(f"{prefix}.id duplicates video id {video_id!r}")
        else:
            seen_ids.add(video_id)

        if not isinstance(video.get("title"), str) or not video["title"].strip():
            errors.append(f"{prefix}.title must be a non-empty string")
        if not _valid_url(video.get("url")):
            errors.append(f"{prefix}.url must be a valid HTTP(S) URL")
        errors.extend(_optional_record_errors(prefix, video))

    return errors
