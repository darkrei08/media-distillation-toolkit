"""Field-ownership reconciliation between the manifest and Pinchflat-NGX.

Pinchflat owns download facts. The manifest owns corpus membership and
transcript decisions. Reconciliation also verifies the operator-provided
TrueNAS-mounted media root without deleting records or files.
"""

import copy
import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from .pinchflat import DOWNLOADED, FAILED, PinchflatMedia

DECLARED = "declared"
ADOPTED = "adopted"


def _apply_queue_facts(record: dict, item: PinchflatMedia) -> None:
    record["pinchflat_media_id"] = item.media_id
    record["queue_status"] = item.status
    if item.error:
        record["queue_error"] = item.error
    else:
        record.pop("queue_error", None)


def _apply_subtitle_facts(record: dict, item: PinchflatMedia) -> None:
    record["platform_subtitles"] = bool(item.subtitle_paths)
    record["subtitle_paths"] = list(item.subtitle_paths)


def _artifact_path(root: Path, item: PinchflatMedia) -> Path | None:
    if item.artifact_path is None:
        return None
    candidate = (root / item.artifact_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    if item.artifact_bytes is not None and candidate.stat().st_size != item.artifact_bytes:
        return None
    return candidate


def _apply_completed(record: dict, item: PinchflatMedia, media_root: Path) -> None:
    _apply_queue_facts(record, item)
    _apply_subtitle_facts(record, item)
    if _artifact_path(media_root, item) is None:
        record["stale"] = True
        record["queue_error"] = "Pinchflat reported a download, but the artifact is not present on the media root"
        return
    record.pop("stale", None)
    record.pop("unverified", None)
    record["artifact_path"] = item.artifact_path
    if item.artifact_bytes is not None:
        record["artifact_bytes"] = item.artifact_bytes
    if item.completed_at is not None:
        record["artifact_completed_at"] = item.completed_at


def _apply_failed(record: dict, item: PinchflatMedia) -> None:
    record.pop("unverified", None)
    record["stale"] = True
    _apply_queue_facts(record, item)


def _adopt(item: PinchflatMedia, media_root: Path) -> dict:
    record = {
        "id": hashlib.sha1(item.url.encode("utf-8")).hexdigest()[:16],
        "title": item.title or item.url,
        "url": item.url,
        "origin": ADOPTED,
    }
    _apply_completed(record, item, media_root)
    return record


def _newest_by_url(items: Sequence[PinchflatMedia]) -> dict[str, PinchflatMedia]:
    by_url: dict[str, PinchflatMedia] = {}
    for item in items:
        by_url.setdefault(item.url, item)
    return by_url


def reconcile(manifest: Mapping, items: Sequence[PinchflatMedia], media_root: str | Path) -> dict:
    """Apply Pinchflat facts and verify artifacts below the TrueNAS media root."""
    if not isinstance(manifest, Mapping):
        raise ValueError("manifest must be a JSON object")
    videos = manifest.get("videos")
    if not isinstance(videos, list):
        raise ValueError("manifest.videos must be a JSON array")
    root = Path(media_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"media root does not exist or is not a directory: {root}")

    result = copy.deepcopy(dict(manifest))
    videos = result["videos"]
    for index, record in enumerate(videos):
        if not isinstance(record, dict):
            raise ValueError(f"videos[{index}] must be a JSON object")

    by_id = {item.media_id: item for item in items}
    by_url = _newest_by_url(items)
    matched_ids: set[str] = set()
    matched_urls: set[str] = set()

    for record in videos:
        media_id = record.get("pinchflat_media_id")
        item = by_id.get(media_id) if isinstance(media_id, str) else None
        if item is None:
            url = record.get("url")
            item = by_url.get(url) if isinstance(url, str) else None
        if item is None:
            record["unverified"] = True
            continue
        matched_ids.add(item.media_id)
        matched_urls.add(item.url)
        if item.status == DOWNLOADED:
            _apply_completed(record, item, root)
        elif item.status == FAILED:
            _apply_failed(record, item)
        else:
            _apply_queue_facts(record, item)
            _apply_subtitle_facts(record, item)

    for item in items:
        if item.status != DOWNLOADED or item.media_id in matched_ids or item.url in matched_urls:
            continue
        videos.append(_adopt(item, root))
        matched_ids.add(item.media_id)
        matched_urls.add(item.url)

    return result
