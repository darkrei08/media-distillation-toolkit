"""Command-line interface for media-distillation-toolkit."""

import argparse
import json
import sys
from pathlib import Path

from .manifest import validate_manifest
from .rights_gate import validate_gate
from .timed_transcript import parse_timed_transcript
from .transcript import render_transcript


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"could not read JSON from {path}: {error}") from error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="micio-distill")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate", help="validate a playlist manifest")
    validate_parser.add_argument("manifest", type=Path)

    render_parser = subparsers.add_parser("render", help="render a transcript as Markdown")
    render_parser.add_argument("transcript", type=Path)
    render_parser.add_argument("--output", required=True, type=Path)

    timed_parser = subparsers.add_parser("timed", help="convert WebVTT/SRT/ASS to CJ-1 timed records JSON")
    timed_parser.add_argument("input", type=Path)
    timed_parser.add_argument("--output", required=True, type=Path)
    timed_parser.add_argument("--format", choices=["vtt", "srt", "ass"], default=None)

    gate_parser = subparsers.add_parser("gate", help="validate a WF-10 rights gate record (validate-first before enqueue)")
    gate_parser.add_argument("gate", type=Path)
    gate_parser.add_argument("--now", default=None, help="RFC 3339 instant to evaluate expiry against (default: now)")

    args = parser.parse_args(argv)
    try:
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
                    print(f"invalid: {error}", file=sys.stderr)
                return 1
            print(f"valid: {args.manifest}")
            return 0

        args.output.write_text(render_transcript(data), encoding="utf-8")
        print(f"rendered: {args.output}")
        return 0
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
