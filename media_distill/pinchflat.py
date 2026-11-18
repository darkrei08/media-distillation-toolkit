"""Standard-library client for the Pinchflat-NGX management API."""

import base64
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API_URL_ENV = "PINCHFLAT_URL"
USERNAME_ENV = "PINCHFLAT_USERNAME"
PASSWORD_ENV = "PINCHFLAT_PASSWORD"
PROFILE_ENV = "PINCHFLAT_MEDIA_PROFILE_ID"
DEFAULT_API_URL = "http://127.0.0.1:8945"
CONTAINER_MEDIA_ROOT = PurePosixPath("/downloads")
MEDIA_LIMIT = 500

DOWNLOADED = "downloaded"
FAILED = "failed"
PENDING = "pending"


class PinchflatError(RuntimeError):
    """Pinchflat is unreachable or answered with an unexpected shape."""


@dataclass(frozen=True)
class PinchflatMedia:
    """Facts read from one Pinchflat media item."""

    media_id: str
    url: str
    title: str
    status: str
    artifact_path: str | None = None
    artifact_bytes: int | None = None
    completed_at: str | None = None
    error: str | None = None
    subtitle_paths: tuple[str, ...] = ()


def _string(raw: Mapping, key: str, *, required: bool) -> str | None:
    value = raw.get(key)
    if value is None:
        if required:
            raise PinchflatError(f"media field {key!r} is missing")
        return None
    if not isinstance(value, str):
        raise PinchflatError(f"media field {key!r} must be a string")
    if required and not value.strip():
        raise PinchflatError(f"media field {key!r} must be a non-empty string")
    return value


def _count(raw: Mapping, key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise PinchflatError(f"media field {key!r} must be a non-negative integer")
    return value


def _relative_media_path(value: str, *, field: str) -> str:
    path = PurePosixPath(value)
    try:
        relative = path.relative_to(CONTAINER_MEDIA_ROOT)
    except ValueError:
        raise PinchflatError(f"media field {field!r} must be below /downloads") from None
    if not relative.parts or ".." in relative.parts:
        raise PinchflatError(f"media field {field!r} must name a file below /downloads")
    return str(relative)


def _subtitle_paths(raw: Mapping) -> tuple[str, ...]:
    value = raw.get("subtitle_filepaths", [])
    if not isinstance(value, list):
        raise PinchflatError("media field 'subtitle_filepaths' must be an array")
    paths: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, list) or len(entry) != 2 or not all(isinstance(part, str) for part in entry):
            raise PinchflatError(f"media field 'subtitle_filepaths[{index}]' must be [language, path]")
        paths.append(_relative_media_path(entry[1], field=f"subtitle_filepaths[{index}][1]"))
    return tuple(paths)


def parse_media(raw: object) -> PinchflatMedia:
    """Build a PinchflatMedia from one API item, refusing malformed data."""
    if not isinstance(raw, Mapping):
        raise PinchflatError("media item must be a JSON object")
    media_id = raw.get("id")
    if not isinstance(media_id, int) or isinstance(media_id, bool) or media_id < 1:
        raise PinchflatError("media field 'id' must be a positive integer")
    artifact = _string(raw, "media_filepath", required=False)
    error = _string(raw, "last_error", required=False)
    status = DOWNLOADED if artifact else FAILED if error else PENDING
    return PinchflatMedia(
        media_id=str(media_id),
        url=_string(raw, "original_url", required=True) or "",
        title=_string(raw, "title", required=True) or "",
        status=status,
        artifact_path=_relative_media_path(artifact, field="media_filepath") if artifact else None,
        artifact_bytes=_count(raw, "media_size_bytes"),
        completed_at=_string(raw, "media_downloaded_at", required=False),
        error=error,
        subtitle_paths=_subtitle_paths(raw),
    )


class PinchflatClient:
    """The narrow Pinchflat-NGX API surface used by the toolkit."""

    def __init__(
        self,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        media_profile_id: int | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._base_url = (base_url or os.environ.get(API_URL_ENV) or DEFAULT_API_URL).rstrip("/")
        self._username = username if username is not None else os.environ.get(USERNAME_ENV, "")
        self._password = password if password is not None else os.environ.get(PASSWORD_ENV, "")
        profile = media_profile_id if media_profile_id is not None else os.environ.get(PROFILE_ENV, "")
        if isinstance(profile, bool) or (isinstance(profile, int) and profile < 1):
            raise ValueError(f"{PROFILE_ENV} must be a positive integer")
        if isinstance(profile, str):
            try:
                profile = int(profile)
            except ValueError:
                profile = 0
        self._media_profile_id = profile or None
        self._timeout = timeout

    def submit(self, urls: Sequence[str]) -> int:
        """Create one Pinchflat source for each URL."""
        if not urls:
            raise ValueError("at least one URL is required")
        if self._media_profile_id is None:
            raise PinchflatError(f"{PROFILE_ENV} is not set; Pinchflat requires a media profile")
        accepted = 0
        for url in urls:
            if not isinstance(url, str) or not url.strip():
                raise ValueError("URLs must be non-empty strings")
            self._request(
                "POST",
                "/sources",
                body={
                    "source": {
                        "original_url": url,
                        "media_profile_id": self._media_profile_id,
                        "download_media": True,
                    }
                },
            )
            accepted += 1
        return accepted

    def list_media(self) -> list[PinchflatMedia]:
        """Read the documented bounded media listing."""
        payload = self._request("GET", "/api/media", query={"limit": MEDIA_LIMIT})
        if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
            raise PinchflatError("unexpected response from /api/media: missing 'data' array")
        return [parse_media(raw) for raw in payload["data"]]

    def get_media(self, media_id: str) -> PinchflatMedia:
        """Inspect one media item."""
        return parse_media(self._request("GET", f"/api/media/{quote(media_id, safe='')}"))

    def retry(self, media_id: str) -> dict:
        """Force Pinchflat to queue the media item again after a failure."""
        payload = self._request("POST", f"/api/media/{quote(media_id, safe='')}/actions/download")
        if not isinstance(payload, Mapping):
            raise PinchflatError("unexpected response from Pinchflat download action: expected a JSON object")
        return dict(payload)

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, object] | None = None,
        body: object | None = None,
    ) -> object:
        if not self._username or not self._password:
            raise PinchflatError(f"{USERNAME_ENV} and {PASSWORD_ENV} must be set; Pinchflat requires authentication")
        url = f"{self._base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        credentials = base64.b64encode(f"{self._username}:{self._password}".encode("utf-8")).decode("ascii")
        headers = {"Accept": "application/json", "Authorization": f"Basic {credentials}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(url, data=data, headers=headers, method=method), timeout=self._timeout) as response:
                raw = response.read()
        except HTTPError as error:
            raise PinchflatError(f"{method} {path} failed with HTTP {error.code}") from None
        except (URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise PinchflatError(f"{method} {path} failed: {reason}") from None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise PinchflatError(f"{method} {path} returned invalid JSON") from None
