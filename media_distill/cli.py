"""Command-line interface for media-distillation-toolkit."""

import argparse
import json
import os
import sys
from pathlib import Path

from .asr import ASRError, transcribe_audio
from .manifest import validate_manifest
from .pinchflat import PinchflatClient, PinchflatError
from .reconcile import reconcile
from .subtitles import parse_subtitles
from .transcript import render_transcript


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

    retry_parser = subparsers.add_parser("retry", help="retry a failed Pinchflat media item")
    retry_parser.add_argument("media_id", metavar="MEDIA_ID")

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

    args = parser.parse_args(argv)
    try:
        if args.command == "subtitles":
            raw = args.input.read_text(encoding="utf-8-sig")
            transcript = parse_subtitles(raw)
            _write_manifest(transcript, args.output)
            _emit(f"subtitles: {args.output} and {len(transcript['segments'])} segments")
            return 0

        if args.command == "enqueue":
            _emit(f"sources created: {PinchflatClient().submit(args.urls)}")
            return 0

        if args.command == "retry":
            response = PinchflatClient().retry(args.media_id)
            _emit(response.get("message", f"retry queued: {args.media_id}"))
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
