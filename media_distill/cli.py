"""Command-line interface for media-distillation-toolkit."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .asr import ASRError, transcribe_audio
from .manifest import validate_manifest
from .pinchflat import PinchflatClient, PinchflatError
from .reconcile import reconcile
from .subtitles import parse_subtitles
from .rights_gate import check_enqueue, validate_gate
from .timed_transcript import parse_timed_transcript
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

    args = parser.parse_args(argv)
    try:
        if args.command == "subtitles":
            raw = args.input.read_text(encoding="utf-8-sig")
            transcript = parse_subtitles(raw)
            _write_manifest(transcript, args.output)
            _emit(f"subtitles: {args.output} and {len(transcript['segments'])} segments")
            return 0

        if args.command == "enqueue":
            from datetime import datetime, timezone

            gate_record = _read_json(args.gate)
            ok, reasons = check_enqueue(gate_record, datetime.now(timezone.utc))
            if not ok:
                for reason in reasons:
                    _emit(f"denied: {reason}", err=True)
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
        data = _read_json(args.manifest if args.command == "validate" else args.transcript)
        if args.command == "validate":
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
    except (ASRError, OSError, ValueError, PinchflatError) as error:
        _emit(f"error: {error}", err=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
