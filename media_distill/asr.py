"""Dependency-free host contract for external local ASR adapters."""

import json
import math
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path


class ASRError(RuntimeError):
    """An audio, adapter-process, or adapter-output contract failure."""


def _timestamp(value: object, field: str, index: int) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ASRError(f"adapter output segments[{index}].{field} must be a number")
    try:
        if not math.isfinite(float(value)) or value < 0:
            raise ASRError(f"adapter output segments[{index}].{field} must be a finite non-negative number")
    except (OverflowError, ValueError):
        raise ASRError(f"adapter output segments[{index}].{field} must be a finite non-negative number") from None
    return value


def validate_transcript(payload: object) -> dict[str, object]:
    """Validate and normalize the JSON object emitted by an ASR adapter."""
    if not isinstance(payload, Mapping):
        raise ASRError("adapter output must be a JSON object")
    raw_segments = payload.get("segments")
    if not isinstance(raw_segments, list):
        raise ASRError("adapter output must contain a segments array")

    result: dict[str, object] = {}
    language = payload.get("language")
    if language is not None:
        if not isinstance(language, str) or not language.strip():
            raise ASRError("adapter output language must be a non-empty string")
        result["language"] = language

    segments: list[dict[str, object]] = []
    for index, raw_segment in enumerate(raw_segments):
        if not isinstance(raw_segment, Mapping):
            raise ASRError(f"adapter output segments[{index}] must be a JSON object")
        text = raw_segment.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ASRError(f"adapter output segments[{index}].text must be a non-empty string")
        # Canonical contract: integer milliseconds (start_ms/end_ms).
        # Legacy float-second start/end accepted on read for old adapters.
        if "start_ms" in raw_segment:
            start_ms = raw_segment.get("start_ms")
            if isinstance(start_ms, bool) or not isinstance(start_ms, int) or start_ms < 0:
                raise ASRError(f"adapter output segments[{index}].start_ms must be a non-negative integer")
            start = start_ms / 1000
        elif "start" in raw_segment:
            start = _timestamp(raw_segment.get("start"), "start", index)
            start_ms = int(round(float(start) * 1000))
        else:
            raise ASRError(f"adapter output segments[{index}].start_ms is required")
        segment: dict[str, object] = {"start": start, "start_ms": start_ms, "text": text}
        if "end_ms" in raw_segment:
            end_ms = raw_segment.get("end_ms")
            if isinstance(end_ms, bool) or not isinstance(end_ms, int) or end_ms < 0:
                raise ASRError(f"adapter output segments[{index}].end_ms must be a non-negative integer")
            if end_ms < start_ms:
                raise ASRError(f"adapter output segments[{index}].end_ms must not precede start_ms")
            segment["end"] = end_ms / 1000
            segment["end_ms"] = end_ms
        elif "end" in raw_segment:
            end = _timestamp(raw_segment["end"], "end", index)
            if end < start:
                raise ASRError(f"adapter output segments[{index}].end must not precede start")
            segment["end"] = end
            segment["end_ms"] = int(round(float(end) * 1000))
        speaker = raw_segment.get("speaker")
        if speaker is not None:
            if not isinstance(speaker, str) or not speaker.strip():
                raise ASRError(f"adapter output segments[{index}].speaker must be a non-empty string")
            segment["speaker"] = speaker
        segments.append(segment)

    result["segments"] = segments
    return result


def _adapter_error_detail(stderr: str) -> str:
    detail = stderr.strip()
    if not detail:
        return ""
    return f": {detail[-500:]}"


def transcribe_audio(
    audio_path: str | Path,
    output_path: str | Path,
    adapter_command: Sequence[str],
) -> dict[str, object]:
    """Run an external adapter and atomically publish its validated transcript.

    The adapter must accept ``--input PATH --output PATH`` and write a JSON
    object containing timestamped ``segments`` to the output path. It must not
    modify Pinchflat or manifest state.
    """
    audio = Path(audio_path)
    output = Path(output_path)
    if not audio.is_file():
        raise ASRError(f"audio file does not exist: {audio}")
    try:
        if audio.stat().st_size == 0:
            raise ASRError(f"audio file is empty: {audio}")
    except OSError as error:
        raise ASRError(f"could not inspect audio file {audio}: {error}") from error
    if audio.resolve() == output.resolve():
        raise ASRError("audio input and transcript output must differ")
    if isinstance(adapter_command, (str, bytes)) or not adapter_command:
        raise ASRError("ASR adapter command is required")
    command = [str(part) for part in adapter_command]
    if not all(command):
        raise ASRError("ASR adapter command contains an empty argument")
    if not output.parent.is_dir():
        raise ASRError(f"output directory does not exist: {output.parent}")

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{output.name}.",
            suffix=".tmp",
            dir=output.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        try:
            completed = subprocess.run(
                command + ["--input", str(audio), "--output", str(temporary_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
        except FileNotFoundError as error:
            raise ASRError(f"ASR adapter could not be executed: {command[0]}") from error
        except OSError as error:
            raise ASRError(f"ASR adapter could not be executed: {error}") from error
        if completed.returncode != 0:
            raise ASRError(
                f"ASR adapter failed with exit code {completed.returncode}"
                f"{_adapter_error_detail(completed.stderr)}"
            )
        if not temporary_path.is_file():
            raise ASRError("ASR adapter did not create its output file")
        try:
            payload = json.loads(temporary_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ASRError(f"ASR adapter output is invalid JSON: {error}") from error
        transcript = validate_transcript(payload)
        os.replace(temporary_path, output)
        temporary_path = None
        return transcript
    except OSError as error:
        raise ASRError(f"could not publish transcript {output}: {error}") from error
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
