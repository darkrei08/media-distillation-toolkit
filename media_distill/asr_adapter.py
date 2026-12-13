"""Optional faster-whisper adapter (``python -m media_distill.asr_adapter``).

Ships inside the wheel so installed environments can discover it; the
faster-whisper dependency itself stays optional (see the `asr` extra).
"""

import argparse
import json
import logging
from pathlib import Path


logger = logging.getLogger(__name__)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Transcribe local audio with faster-whisper")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model", default="large-v3")
    parser.add_argument("--language")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--no-vad-filter", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.input.is_file():
        logger.error("audio file does not exist: %s", args.input)
        return 1
    try:
        if args.input.stat().st_size == 0:
            logger.error("audio file is empty: %s", args.input)
            return 1
    except OSError as error:
        logger.error("could not inspect audio file %s: %s", args.input, error)
        return 1

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        logger.error("faster-whisper is not installed in this adapter runtime")
        return 1

    try:
        model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
        segments, info = model.transcribe(
            str(args.input),
            language=args.language,
            vad_filter=not args.no_vad_filter,
        )
        result_segments = []
        for index, segment in enumerate(segments):
            try:
                result_segments.append(
                    {
                        "start_ms": int(round(segment.start * 1000)),
                        "end_ms": int(round(segment.end * 1000)),
                        "text": segment.text,
                    }
                )
            except (AttributeError, TypeError) as error:
                raise ValueError(f"malformed faster-whisper segment at index {index}: {error}") from error
        result = {"segments": result_segments}
        language = getattr(info, "language", None)
        if language is not None:
            result["language"] = language
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        logger.error("faster-whisper transcription failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
