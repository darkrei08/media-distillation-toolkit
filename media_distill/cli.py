"""Command-line interface for media-distillation-toolkit."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

from .asr import ASRError, transcribe_audio
from .manifest import validate_manifest
from .pinchflat import PinchflatClient, PinchflatError
from .reconcile import reconcile
from .subtitles import parse_subtitles
from .rights_gate import validate_gate
from .timed_transcript import parse_timed_transcript, transcript_timed_hash
from .citations import build_citation
from .speech_coverage import Segment as SpeechSegment
from .speech_coverage import SpeechCoverageError, audit_media
from .transcript import render_transcript
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"could not read JSON from {path}: {error}") from error


def _write_manifest(manifest: object, path: Path) -> None:
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def _emit(message: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    stream.write(f"{message}\n")


def _scope_url(value: str) -> str:
    # Identity for gate coverage: scheme://host/path?query, userinfo and
    # fragment dropped. Query is kept: it carries the video identity
    # (e.g. watch?v=...) that path-only comparison would collapse.
    parts = urlsplit(value)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, host, parts.path, parts.query, ""))


_IDENTITY_QUERY_PARAMS = frozenset({"v", "list", "id", "video_id"})


def _submitted_url(value: str) -> str:
    # URL handed to Pinchflat: identity form carrying only allowlisted
    # identity query parameters (e.g. watch?v=...), so signed/credential
    # parameters (sig, auth, token, ...) never enter acquisition
    # metadata. Used only for submission; gate coverage compares the
    # full identity form.
    parts = urlsplit(_scope_url(value))
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() in _IDENTITY_QUERY_PARAMS and re.fullmatch(r"[\w\-]+", v)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))


_CREDENTIAL_QUERY_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "accesskey",
    "auth",
    "cookie",
    "session",
    "signature",
    "sig",
    "credential",
    "privatekey",
)


def _is_credential_query_param(key: str) -> bool:
    # Normalized key (lowercase, non-alnum stripped): accessToken,
    # AWSAccessKeyId and api-key all collapse to a checked fragment.
    # An exact normalized "key" is also a credential key (e.g. a bare
    # ?key=... API key); substring matching would wrongly scrub
    # unrelated parameters such as "keyword".
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    return normalized == "key" or any(
        fragment in normalized for fragment in _CREDENTIAL_QUERY_FRAGMENTS
    )


def _scrub_url(value: object) -> str | None:
    # Scrub a URL for emit/copy sites: _scope_url drops userinfo and the
    # fragment, and credential-shaped query parameters (token, secret,
    # api_key, ...) are removed so embedded credentials never reach
    # manifests or CLI output. Non-string/empty/unparseable input -> None.
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urlsplit(_scope_url(value))
    except ValueError:
        return None
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_credential_query_param(k)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), ""))


_RUN_PIPELINE_VERSION = "micio-distill-run:v1"
_RUN_OUTPUTS = ("segments.json", "citations.json", "notes.md")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_SUBTITLE_SUFFIXES = {".srt": "srt", ".vtt": "vtt", ".ass": "ass"}


def _resolve_project(value: str, media_root: Path | None) -> Path:
    candidate = Path(value)
    if candidate.is_dir():
        return candidate
    if not _SLUG_RE.match(value):
        raise ValueError(f"invalid project slug: {value!r}")
    if media_root is None:
        raise ValueError("--media-root, TRUENAS_MEDIA_ROOT, or PINCHFLAT_MEDIA_ROOT is required")
    return media_root / "projects" / value


def _processing_fingerprint(raw: bytes) -> str:
    payload = (
        _RUN_PIPELINE_VERSION.encode("utf-8") + b"\x00"
        + hashlib.sha256(raw).digest() + b"\x00"
        + unicodedata.unidata_version.encode("ascii")
    )
    return hashlib.sha256(payload).hexdigest()


def _subtitle_files(input_dir: Path, video_id: str) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if input_dir.is_dir():
        for path in sorted(input_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in _SUBTITLE_SUFFIXES:
                continue
            stem = path.name[: -len(path.suffix)]
            if stem == video_id:
                lang = "orig"
            elif stem.startswith(video_id + "."):
                lang = stem[len(video_id) + 1:] or "orig"
            else:
                continue
            found.append((lang, path))
    return found


def _cache_hit(out_dir: Path, transcript_path: Path, fingerprint: str) -> bool:
    cache_path = out_dir / "cache.json"
    if not cache_path.is_file() or not transcript_path.is_file():
        return False
    if any(not (out_dir / name).is_file() for name in _RUN_OUTPUTS):
        return False
    try:
        cache = _read_json(cache_path)
    except ValueError:
        return False
    return (
        isinstance(cache, dict)
        and cache.get("pipeline_version") == _RUN_PIPELINE_VERSION
        and cache.get("processing_fingerprint") == fingerprint
    )


def _distill_one(proj: Path, video_id: str, subtitle: Path, lang: str) -> tuple[str, int | None]:
    raw_bytes = subtitle.read_bytes()
    text = raw_bytes.decode("utf-8-sig")
    fingerprint = _processing_fingerprint(raw_bytes)
    transcript_path = proj / "transcripts" / f"{video_id}.{lang}.json"
    out_dir = proj / "distilled" / f"{video_id}.{lang}"
    if _cache_hit(out_dir, transcript_path, fingerprint):
        return "skipped", None
    transcript = parse_subtitles(text)
    parsed = parse_timed_transcript(text, _SUBTITLE_SUFFIXES[subtitle.suffix.lower()])
    timed_hash = transcript_timed_hash(parsed.records)
    natural_key = f"media-distillation|youtube|{video_id}"
    citations = [
        build_citation(
            record,
            transcript_timed_hash_hex=timed_hash,
            processing_fingerprint=fingerprint,
            natural_key=natural_key,
        )
        for record in parsed.records
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    _write_manifest(transcript, transcript_path)
    _write_manifest(
        {"records": parsed.records, "quarantine": parsed.quarantine},
        out_dir / "segments.json",
    )
    _write_manifest(
        {
            "video_id": video_id,
            "natural_key": natural_key,
            "transcript_timed_hash": timed_hash,
            "processing_fingerprint": fingerprint,
            "citations": citations,
        },
        out_dir / "citations.json",
    )
    (out_dir / "notes.md").write_text(render_transcript(transcript), encoding="utf-8")
    _write_manifest(
        {
            "pipeline_version": _RUN_PIPELINE_VERSION,
            "processing_fingerprint": fingerprint,
            "input_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "outputs": list(_RUN_OUTPUTS),
        },
        out_dir / "cache.json",
    )
    return "done", len(transcript["segments"])


def _speech_segments(data: object) -> list[SpeechSegment]:
    # Accept a transcript array or {"segments": [...]} (transcript.py shape).
    # Canonical timestamps are integer *_ms; legacy start/end seconds work too.
    if isinstance(data, list):
        raw_segments = data
    elif isinstance(data, dict) and isinstance(data.get("segments"), list):
        raw_segments = data["segments"]
    else:
        raise ValueError("transcript must be a JSON array or an object with a segments array")
    segments: list[SpeechSegment] = []
    for index, raw in enumerate(raw_segments):
        if not isinstance(raw, dict):
            raise ValueError(f"segments[{index}] must be a JSON object")
        text = raw.get("text")
        if not isinstance(text, str):
            raise ValueError(f"segments[{index}].text must be a string")
        bounds: list[int] = []
        for ms_field, s_field in (("start_ms", "start"), ("end_ms", "end")):
            if ms_field in raw:
                value = raw[ms_field]
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"segments[{index}].{ms_field} must be an integer")
                bounds.append(value)
            elif s_field in raw:
                value = raw[s_field]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"segments[{index}].{s_field} must be a number")
                bounds.append(int(round(float(value) * 1000)))
            else:
                raise ValueError(f"segments[{index}].{ms_field} is required")
        segments.append(SpeechSegment(bounds[0], bounds[1], text))
    return segments


def _error_label(error: BaseException) -> str:
    # Records persisted to manifests must not embed full host paths: keep
    # only the exception type and the file basename.
    if isinstance(error, OSError) and error.filename:
        detail = error.strerror or "I/O error"
        return f"{type(error).__name__}: {Path(error.filename).name}: {detail}"
    return str(error)


_ABS_PATH_TOKEN_RE = re.compile(r"(?<![\w/])/(?!/)(?:[^\s\"']+/)*[^\s\"']*")


def _sanitize_path_tokens(text: str) -> str:
    # A tool --version line or a downloaded info.json title can embed a
    # full host path, standalone or after "="/":" (e.g.
    # --prefix=/opt/host/build, file=/opt/host/secret/path.mp4); replace
    # each absolute-path-like token with its basename. The lookbehind
    # leaves dates/words (2026/01/02) and URLs (https://...) untouched.
    def _basename(match: re.Match[str]) -> str:
        return Path(match.group(0)).name or match.group(0)

    return _ABS_PATH_TOKEN_RE.sub(_basename, text)


def _srt_lang(path: Path) -> str:
    match = re.search(r"\]\.(?P<lang>[A-Za-z0-9_-]+)\.srt$", path.name, re.IGNORECASE)
    return match.group("lang").lower() if match else "orig"


def _discover_downloads(media_root: Path, known_ids: set[str]) -> tuple[list[dict], list[dict]]:
    # Pinchflat monitoring downloads new playlist items into per-lesson
    # folders under the media root; anything there whose info.json id is
    # not in the project manifest yet is new work for the project.
    new: list[dict] = []
    pending: list[dict] = []
    if not media_root.is_dir():
        return new, pending
    courses = [
        p for p in media_root.iterdir()
        if p.is_dir() and p.name != "projects" and not p.name.startswith(".")
    ]
    for course in sorted(courses):
        for lesson in sorted(p for p in course.iterdir() if p.is_dir()):
            infos = sorted(lesson.glob("*.info.json"))
            if not infos:
                continue
            try:
                info = _read_json(infos[0])
            except ValueError:
                continue
            if not isinstance(info, dict):
                continue
            video_id = info.get("id")
            if not isinstance(video_id, str) or not video_id or video_id in known_ids:
                continue
            known_ids.add(video_id)
            files = [p for p in sorted(lesson.iterdir()) if p.is_file()]
            mp4s = [p for p in files if p.suffix.lower() == ".mp4" and f"[{video_id}]" in p.name]
            srts = [p for p in files if p.suffix.lower() == ".srt" and f"[{video_id}]" in p.name]
            title = info.get("title")
            raw_title = title if isinstance(title, str) and title.strip() else lesson.name
            entry: dict = {
                "id": video_id,
                "title": _sanitize_path_tokens(raw_title),
                "url": _scrub_url(info.get("webpage_url"))
                or f"https://www.youtube.com/watch?v={video_id}",
            }
            if mp4s and srts:
                entry["mp4"] = mp4s[0]
                entry["srt"] = srts[0]
                new.append(entry)
            elif mp4s:
                pending.append(entry)
    return new, pending


def _import_download(proj: Path, candidate: dict) -> None:
    input_dir = proj / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    video_id = candidate["id"]
    shutil.copy2(candidate["mp4"], input_dir / f"{video_id}.mp4")
    lang = _srt_lang(candidate["srt"])
    dst_srt = input_dir / (f"{video_id}.srt" if lang == "orig" else f"{video_id}.{lang}.srt")
    shutil.copy2(candidate["srt"], dst_srt)


def _watch_project(args: argparse.Namespace) -> int:
    proj = _resolve_project(args.project, args.media_root)
    if args.media_root is None:
        raise ValueError("--media-root, TRUENAS_MEDIA_ROOT, or PINCHFLAT_MEDIA_ROOT is required")
    manifest_path = proj / "manifests" / "playlist.json"
    manifest = _read_json(manifest_path)
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    errors = validate_manifest(manifest)
    if errors:
        for error in errors:
            _emit(f"invalid: {error}", err=True)
        return 1
    known_ids = {video["id"] for video in manifest["videos"]}
    new, pending = _discover_downloads(args.media_root, known_ids)
    for entry in pending:
        _emit(f"watch: {entry['id']} needs_transcription")
    if args.dry_run:
        for entry in new:
            _emit(f"watch: {entry['id']} new (dry-run)")
        _emit(f"watch: {len(new)} new, {len(pending)} pending, 0 imported")
        return 0
    if not new:
        _emit(f"watch: 0 new, {len(pending)} pending, 0 imported")
        return 0
    for entry in new:
        _import_download(proj, entry)
        manifest["videos"].append(
            {"id": entry["id"], "title": entry["title"], "url": _scrub_url(entry.get("url"))}
        )
        _emit(f"watch: {entry['id']} imported")
    _write_manifest(manifest, manifest_path)
    rc = _run_project(argparse.Namespace(project=str(proj), media_root=args.media_root))
    _emit(f"watch: {len(new)} new, {len(pending)} pending, {len(new)} imported")
    return rc


def _run_project(args: argparse.Namespace) -> int:
    proj = _resolve_project(args.project, args.media_root)
    manifest = _read_json(proj / "manifests" / "playlist.json")
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    errors = validate_manifest(manifest)
    if errors:
        for error in errors:
            _emit(f"invalid: {error}", err=True)
        return 1
    results: list[dict] = []
    failed = False
    for video in manifest["videos"]:
        video_id = video["id"]
        files = _subtitle_files(proj / "input", video_id)
        if not files:
            failed = True
            results.append(
                {"id": video_id, "status": "error", "error": "no subtitle file in input/"}
            )
            _emit(f"run: {video_id} error: no subtitle file in input/", err=True)
            continue
        for lang, subtitle in files:
            try:
                status, segments = _distill_one(proj, video_id, subtitle, lang)
            except (OSError, ValueError) as error:
                failed = True
                results.append(
                    {"id": video_id, "lang": lang, "status": "error", "error": _error_label(error)}
                )
                _emit(f"run: {video_id} error: {error}", err=True)
                continue
            entry: dict = {"id": video_id, "lang": lang, "status": status}
            if segments is not None:
                entry["segments"] = segments
            results.append(entry)
            suffix = f" ({segments} segments)" if segments is not None else ""
            _emit(f"run: {video_id} {status}{suffix}")
    summary = {
        "project": proj.name,
        "pipeline_version": _RUN_PIPELINE_VERSION,
        "results": results,
    }
    _write_manifest(summary, proj / "manifests" / "last-run.json")
    return 1 if failed else 0


def _gate_source_url(record: object) -> str:
    if isinstance(record, dict):
        value = record.get("source_url")
        if isinstance(value, str):
            return value
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="micio-distill")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate", help="validate a playlist manifest")
    validate_parser.add_argument("manifest", type=Path)

    render_parser = subparsers.add_parser("render", help="render a transcript as Markdown")
    render_parser.add_argument("transcript", type=Path)
    render_parser.add_argument("--output", required=True, type=Path)

    enqueue_parser = subparsers.add_parser("enqueue", help="add channel, playlist, or video sources to Pinchflat")
    enqueue_parser.add_argument("urls", nargs="+", metavar="URL")
    enqueue_parser.add_argument("--gate", required=True, type=Path, help="WF-10 rights gate record JSON (validate-first)")

    retry_parser = subparsers.add_parser("retry", help="retry a failed Pinchflat media item")
    retry_parser.add_argument("media_id", metavar="MEDIA_ID")
    retry_parser.add_argument("--gate", required=True, type=Path, help="WF-10 rights gate record JSON (validate-first)")

    subtitles_parser = subparsers.add_parser("subtitles", help="convert subtitles to transcript JSON")
    subtitles_parser.add_argument("input", type=Path)
    subtitles_parser.add_argument("--output", required=True, type=Path)

    reconcile_parser = subparsers.add_parser("reconcile", help="apply Pinchflat state to a manifest and verify the media root")
    reconcile_parser.add_argument("manifest", type=Path)
    reconcile_parser.add_argument(
        "--media-root",
        type=Path,
        default=os.environ.get("TRUENAS_MEDIA_ROOT") or os.environ.get("PINCHFLAT_MEDIA_ROOT"),
    )
    reconcile_parser.add_argument("--output", type=Path)

    transcribe_parser = subparsers.add_parser("transcribe", help="run an external local ASR adapter")
    transcribe_parser.add_argument("audio", type=Path)
    transcribe_parser.add_argument("--output", required=True, type=Path)
    transcribe_parser.add_argument(
        "--adapter-command",
        required=True,
        nargs="+",
        metavar="COMMAND",
        help="adapter command; it receives --input PATH --output PATH",
    )

    timed_parser = subparsers.add_parser("timed", help="convert WebVTT/SRT/ASS to CJ-1 timed records JSON")
    timed_parser.add_argument("input", type=Path)
    timed_parser.add_argument("--output", required=True, type=Path)
    timed_parser.add_argument("--format", choices=["vtt", "srt", "ass"], default=None)

    gate_parser = subparsers.add_parser("gate", help="validate a WF-10 rights gate record (validate-first before enqueue)")
    gate_parser.add_argument("gate", type=Path)
    gate_parser.add_argument("--now", default=None, help="RFC 3339 instant to evaluate expiry against (default: now)")

    run_parser = subparsers.add_parser("run", help="distill every video of a project with cache skip")
    run_parser.add_argument("project", help="project slug under <media-root>/projects/ or a project directory")
    run_parser.add_argument(
        "--media-root",
        type=Path,
        default=os.environ.get("TRUENAS_MEDIA_ROOT") or os.environ.get("PINCHFLAT_MEDIA_ROOT"),
    )

    watch_parser = subparsers.add_parser("watch", help="import newly downloaded videos into a project and distill them")
    watch_parser.add_argument("project", help="project slug under <media-root>/projects/ or a project directory")
    watch_parser.add_argument(
        "--media-root",
        type=Path,
        default=os.environ.get("TRUENAS_MEDIA_ROOT") or os.environ.get("PINCHFLAT_MEDIA_ROOT"),
    )
    watch_parser.add_argument("--dry-run", action="store_true", help="report new videos without importing or distilling")

    subparsers.add_parser("doctor", help="report local tool availability as JSON (ffmpeg/ffprobe/tesseract/yt-dlp)")

    # MD-09/#23 hierarchy wrappers over existing implementations.
    status_parser = subparsers.add_parser("status", help="tool availability + optional project summary as JSON")
    status_parser.add_argument("--project", default=None, help="project slug or directory path")
    plan_parser = subparsers.add_parser("plan", help="dry-run: planned distill actions per video, writes nothing")
    plan_parser.add_argument("project", help="project slug under <media-root>/projects/ or a project directory")
    verify_parser = subparsers.add_parser("verify", help="alias of validate: validate a playlist manifest")
    verify_parser.add_argument("manifest", type=Path)
    sync_parser = subparsers.add_parser("sync", help="delegate to course-sync with all following arguments")
    sync_parser.add_argument("sync_args", nargs="*", help="course-sync arguments (--repo/--gate/--playlist/--course-config/--workdir)")
    discover_parser = subparsers.add_parser("discover", help="read-only scan of a media root for new downloads")
    discover_parser.add_argument("media_root", type=Path)
    index_parser = subparsers.add_parser("index", help="generate portable second-brain indexes into a course repo")
    index_parser.add_argument("repo", type=Path)
    audit_parser = subparsers.add_parser("audit-speech", help="audit transcript speech coverage for a media file (JSON report)")
    audit_parser.add_argument("media", type=Path)
    audit_parser.add_argument("--transcript", required=True, type=Path, help="transcript JSON with segments (start_ms/end_ms/text)")
    audit_parser.add_argument("--output", type=Path, default=None, help="also write the JSON report to this file")

    args = parser.parse_args(argv)
    try:
        if args.command == "watch":
            return _watch_project(args)

        if args.command == "run":
            return _run_project(args)

        if args.command == "subtitles":
            raw = args.input.read_text(encoding="utf-8-sig")
            transcript = parse_subtitles(raw)
            _write_manifest(transcript, args.output)
            _emit(f"subtitles: {args.output} and {len(transcript['segments'])} segments")
            return 0

        if args.command == "enqueue":
            from datetime import datetime, timezone

            gate_record = _read_json(args.gate)
            ok, reasons, normalized = validate_gate(gate_record, datetime.now(timezone.utc))
            if not ok:
                for reason in reasons:
                    _emit(f"denied: {reason}", err=True)
                return 1
            if normalized.get("intended_use") not in ("private", "internal"):
                _emit("denied: gate_intended_use_not_acquisition", err=True)
                return 1
            submitted_urls = [_submitted_url(url) for url in args.urls]
            gate_scope = _scope_url(_gate_source_url(gate_record))
            if any(_scope_url(url) != gate_scope for url in args.urls) or any(
                _scope_url(url) != gate_scope for url in submitted_urls
            ):
                _emit("denied: gate_does_not_cover_source", err=True)
                return 1
            _emit(f"sources created: {PinchflatClient().submit(submitted_urls)}")
            return 0

        if args.command == "retry":
            from datetime import datetime, timezone

            gate_record = _read_json(args.gate)
            now = datetime.now(timezone.utc)
            ok, reasons, normalized = validate_gate(gate_record, now)
            if not ok:
                for reason in reasons:
                    _emit(f"denied: {reason}", err=True)
                return 1
            if normalized.get("intended_use") != "private":
                _emit("denied: gate_intended_use_not_private", err=True)
                return 1

            if not re.fullmatch(r"[1-9]\d*", args.media_id):
                _emit("denied: invalid_media_id", err=True)
                return 1
            item = PinchflatClient().get_media(args.media_id)
            if _scope_url(_gate_source_url(gate_record)) != _scope_url(item.url):
                _emit("denied: gate_does_not_cover_media", err=True)
                return 1
            PinchflatClient().retry(args.media_id)
            _emit(f"retry queued: {args.media_id}")
            return 0

        if args.command == "transcribe":
            transcript = transcribe_audio(args.audio, args.output, args.adapter_command)
            _emit(f"transcribed: {args.output} and {len(transcript['segments'])} segments")
            return 0

        if args.command == "reconcile":
            manifest = _read_json(args.manifest)
            if not isinstance(manifest, dict):
                _emit("invalid: manifest must be a JSON object", err=True)
                return 1
            errors = validate_manifest(manifest)
            if errors:
                for error in errors:
                    _emit(f"invalid: {error}", err=True)
                return 1
            if args.media_root is None:
                raise ValueError("--media-root, TRUENAS_MEDIA_ROOT, or PINCHFLAT_MEDIA_ROOT is required")
            client = PinchflatClient()
            result = reconcile(manifest, client.list_media(), args.media_root)
            output = args.output or args.manifest
            _write_manifest(result, output)
            _emit(f"reconciled: {output}")
            return 0

        if args.command == "timed":
            parsed = parse_timed_transcript(args.input.read_text(encoding="utf-8-sig"), args.format)
            payload = {"records": parsed.records, "quarantine": parsed.quarantine}
            args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"timed: {args.output} ({len(parsed.records)} records, {len(parsed.quarantine)} quarantined)")
            return 0
        if args.command == "gate":
            from datetime import datetime, timezone
            gate_record = _read_json(args.gate)
            ok, reasons, _ = validate_gate(gate_record, args.now or datetime.now(timezone.utc))
            if not ok:
                for reason in reasons:
                    print(f"denied: {reason}", file=sys.stderr)
                return 1
            print(f"gate-ok: {args.gate}")
            return 0
        if args.command == "status":
            report: dict = {"tools": {name: shutil.which(name) is not None for name in ("ffmpeg", "ffprobe", "tesseract", "yt-dlp")}}
            if args.project:
                proj = _resolve_project(args.project, None)
                manifest = _read_json(proj / "manifests" / "playlist.json")
                report["project"] = {"name": proj.name, "videos": len(manifest.get("videos", [])) if isinstance(manifest, dict) else 0}
            _emit(json.dumps(report, sort_keys=True))
            return 0 if report["tools"]["ffmpeg"] and report["tools"]["ffprobe"] else 1

        if args.command == "plan":
            proj = _resolve_project(args.project, None)
            manifest = _read_json(proj / "manifests" / "playlist.json")
            errors = validate_manifest(manifest)
            if errors:
                for error in errors:
                    _emit(f"invalid: {error}", err=True)
                return 1
            actions = []
            for video in manifest.get("videos", []):
                vid = video["id"]
                if (proj / "transcripts" / f"{vid}.it.json").is_file():
                    action = "skip-cached"
                elif _subtitle_files(proj / "input", vid):
                    action = "distill"
                else:
                    action = "missing-input"
                actions.append({"id": vid, "action": action})
            _emit(json.dumps({"project": proj.name, "actions": actions}, sort_keys=True))
            return 0

        if args.command == "discover":
            new, pending = _discover_downloads(args.media_root, set())
            def _clean(entry: dict) -> dict:
                return {"id": entry.get("id"), "title": entry.get("title"), "url": _scrub_url(entry.get("url")),
                        "mp4_name": Path(entry["mp4"]).name if entry.get("mp4") else None,
                        "srt_name": Path(entry["srt"]).name if entry.get("srt") else None}
            _emit(json.dumps({"new": [_clean(e) for e in new], "pending": [_clean(e) for e in pending]}, sort_keys=True))
            return 0

        if args.command == "index":
            from .indexes import generate_second_brain_indexes

            _emit(json.dumps(generate_second_brain_indexes(args.repo), sort_keys=True, default=str))
            return 0

        if args.command == "sync":
            from .course_sync import main as _course_sync_main

            return _course_sync_main(args.sync_args or [])

        if args.command == "audit-speech":
            segments = _speech_segments(_read_json(args.transcript))
            report = audit_media(str(args.media), segments).to_dict()
            report["media"] = args.media.name
            if args.output is not None:
                _write_manifest(report, args.output)
            _emit(json.dumps(report, sort_keys=True, ensure_ascii=False))
            return 0

        if args.command == "doctor":
            import subprocess

            def _tool(name: str, version_args: list[str] | None = None) -> dict:
                found = shutil.which(name)
                version = None
                if found and version_args:
                    try:
                        proc = subprocess.run([found, *version_args], capture_output=True, text=True, timeout=15, check=False)
                        lines = ((proc.stdout or "") + (proc.stderr or "")).splitlines()
                        version = _sanitize_path_tokens(lines[0]) if lines else None
                    except (OSError, subprocess.TimeoutExpired):
                        version = None
                # Emit only the executable basename (None when absent): a
                # full shutil.which path leaks the host filesystem layout.
                return {"path": Path(found).name if found else None, "version": version}

            report = {
                "ffmpeg": _tool("ffmpeg", ["-version"]),
                "ffprobe": _tool("ffprobe", ["-version"]),
                "tesseract": _tool("tesseract", ["--version"]),
                "yt-dlp": _tool("yt-dlp", ["--version"]),
            }
            _emit(json.dumps(report, sort_keys=True))
            return 0 if report["ffmpeg"]["path"] and report["ffprobe"]["path"] else 1

        data = _read_json(args.manifest if args.command in ("validate", "verify") else args.transcript)
        if args.command in ("validate", "verify"):
            errors = validate_manifest(data)
            if errors:
                for error in errors:
                    _emit(f"invalid: {error}", err=True)
                return 1
            _emit(f"valid: {args.manifest}")
            return 0

        args.output.write_text(render_transcript(data), encoding="utf-8")
        _emit(f"rendered: {args.output}")
        return 0
    except (ASRError, OSError, ValueError, PinchflatError, SpeechCoverageError) as error:
        _emit(f"error: {error}", err=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
