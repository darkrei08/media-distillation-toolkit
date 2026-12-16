"""Speech-coverage verification for transcripts.

A transcript is complete only if its *actual* segment intervals cover the
speech present in the audio. Reaching the final timestamp proves nothing:
a transcript can start at 00:00, resume at 00:55 and claim 100% duration
coverage while omitting 50 minutes of speech.

This module measures coverage properly:

- Transcript intervals come from the real segment start/end timestamps
  produced by the ASR backend (integer milliseconds, never inferred from
  neighbouring segments).
- Speech intervals are estimated independently of the ASR engine with
  ffmpeg ``silencedetect``. This is still a heuristic (loud music can be
  counted as speech, quiet speech can be missed), so reports keep the
  uncovered-gap list visible instead of a single pass/fail verdict.
- Suspicious low-word-density windows (dense speech, few transcribed
  words) are reported so they can be retranscribed in targeted windows
  instead of re-running the whole source.

All timestamps and durations are integer milliseconds. Malformed
segments are counted, never silently dropped.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field


def _sec_to_ms(seconds: float) -> int:
    return int(round(seconds * 1000))


class SpeechCoverageError(RuntimeError):
    """ffprobe/ffmpeg could not produce a trustworthy measurement."""



@dataclass(frozen=True)
class Segment:
    """One transcript segment with real backend timestamps (int ms)."""

    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Interval:
    start_ms: int
    end_ms: int

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass
class CoverageReport:
    duration_ms: int
    speech_duration_ms: int
    covered_speech_ms: int
    coverage_pct: float
    largest_gap_ms: int
    uncovered: list[Interval] = field(default_factory=list)
    low_density_windows: list[dict] = field(default_factory=list)
    invalid_segments: int = 0
    disposition: str = "ok"

    def to_dict(self) -> dict:
        return {
            "audio_duration_ms": self.duration_ms,
            "covered_speech_ms": self.covered_speech_ms,
            "coverage_pct": round(self.coverage_pct, 2),
            "disposition": self.disposition,
            "invalid_segments": self.invalid_segments,
            "largest_gap_ms": self.largest_gap_ms,
            "low_density_windows": self.low_density_windows,
            "speech_duration_ms": self.speech_duration_ms,
            "uncovered": [
                {"end_ms": i.end_ms, "start_ms": i.start_ms}
                for i in self.uncovered
            ],
        }


def validate_segments(segments: list[Segment]) -> tuple[list[Segment], int]:
    """Keep segments with sane, ordered timestamps; count the rest."""
    valid: list[Segment] = []
    invalid = 0
    for seg in segments:
        if seg.end_ms <= seg.start_ms or seg.start_ms < 0 or not seg.text.strip():
            invalid += 1
            continue
        valid.append(seg)
    valid.sort(key=lambda s: (s.start_ms, s.end_ms))
    return valid, invalid


def merge_intervals(intervals: list[Interval]) -> list[Interval]:
    """Merge overlapping/touching intervals into a sorted disjoint list."""
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda i: (i.start_ms, i.end_ms))
    merged = [ordered[0]]
    for cur in ordered[1:]:
        last = merged[-1]
        if cur.start_ms <= last.end_ms:
            if cur.end_ms > last.end_ms:
                merged[-1] = Interval(last.start_ms, cur.end_ms)
        else:
            merged.append(cur)
    return merged


def subtract_intervals(
    base: list[Interval], cover: list[Interval]
) -> list[Interval]:
    """Return the parts of ``base`` not covered by ``cover`` (both merged)."""
    result: list[Interval] = []
    j = 0
    for b in base:
        cur = b.start_ms
        while j < len(cover) and cover[j].end_ms <= cur:
            j += 1
        k = j
        while k < len(cover) and cover[k].start_ms < b.end_ms:
            c = cover[k]
            if c.start_ms > cur:
                result.append(Interval(cur, min(c.start_ms, b.end_ms)))
            cur = max(cur, c.end_ms)
            if cur >= b.end_ms:
                break
            k += 1
        if cur < b.end_ms:
            result.append(Interval(cur, b.end_ms))
    return [i for i in result if i.duration_ms > 0]


def speech_coverage(
    duration_ms: int,
    speech: list[Interval],
    segments: list[Segment],
    *,
    window_ms: int = 60_000,
    min_window_speech_ms: int = 20_000,
    max_words_per_speech_s: float = 0.8,
) -> CoverageReport:
    """Measure how much independent speech the transcript intervals cover.

    ``segments`` must carry real backend timestamps. Low-density windows:
    fixed windows with at least ``min_window_speech_ms`` of speech but
    fewer than ``max_words_per_speech_s`` transcribed words per
    speech-second.
    """
    duration_ms = max(0, duration_ms)
    valid, invalid = validate_segments(segments)
    # Clamp negative starts to 0, drop empty/backwards intervals, and clamp
    # ends to the audio duration so totals never exceed it.
    speech_merged = merge_intervals(
        [
            Interval(start, end)
            for i in speech
            for start, end in [(max(0, i.start_ms), min(i.end_ms, duration_ms))]
            if end > start
        ]
    )
    cover = merge_intervals(
        [
            Interval(s.start_ms, min(s.end_ms, duration_ms))
            for s in valid
            if s.start_ms < duration_ms
        ]
    )
    uncovered = subtract_intervals(speech_merged, cover)
    speech_total = sum(i.duration_ms for i in speech_merged)
    uncovered_total = sum(i.duration_ms for i in uncovered)
    covered = max(0, speech_total - uncovered_total)
    coverage_pct = (100.0 * covered / speech_total) if speech_total > 0 else 0.0
    largest_gap = max((i.duration_ms for i in uncovered), default=0)

    low_density: list[dict] = []
    if window_ms > 0 and speech_total > 0:
        # Assign each segment's words to the window containing its start,
        # so a segment straddling a boundary is never counted twice.
        words = [
            (s.start_ms, len(s.text.split()))
            for s in valid
            if s.start_ms < duration_ms
        ]
        t = 0
        while t < duration_ms:
            w_end = min(duration_ms, t + window_ms)
            speech_in = sum(
                max(0, min(w_end, i.end_ms) - max(t, i.start_ms))
                for i in speech_merged
                if i.end_ms > t and i.start_ms < w_end
            )
            if speech_in >= min_window_speech_ms:
                n_words = sum(n for a, n in words if t <= a < w_end)
                density = n_words / (speech_in / 1000.0) if speech_in else 0.0
                if density < max_words_per_speech_s:
                    low_density.append(
                        {
                            "end_ms": w_end,
                            "speech_ms": speech_in,
                            "start_ms": t,
                            "words": n_words,
                            "words_per_speech_s": round(density, 3),
                        }
                    )
            t = w_end

    return CoverageReport(
        duration_ms=duration_ms,
        speech_duration_ms=speech_total,
        covered_speech_ms=covered,
        coverage_pct=coverage_pct,
        largest_gap_ms=largest_gap,
        uncovered=uncovered,
        low_density_windows=low_density,
        invalid_segments=invalid,
        disposition="no_speech" if speech_total == 0 else "ok",
    )


def _positive_seconds(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def probe_duration(media_path: str) -> tuple[int, int]:
    """Return (duration_ms, audio_stream_count) via ffprobe.

    The first audio stream's duration is preferred over the container
    format duration. Any probe failure raises SpeechCoverageError;
    duration 0 is never silently reported for a failed probe.
    """
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,duration",
                "-of", "json", media_path,
            ],
            capture_output=True, text=True, timeout=120, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SpeechCoverageError(f"ffprobe failed for {media_path}: {error}") from error
    if proc.returncode != 0:
        raise SpeechCoverageError(
            f"ffprobe failed with exit code {proc.returncode} for {media_path}"
        )
    if not (proc.stdout or "").strip():
        raise SpeechCoverageError(f"ffprobe produced no output for {media_path}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise SpeechCoverageError(f"ffprobe produced invalid JSON for {media_path}: {error}") from error
    if not isinstance(data, dict):
        raise SpeechCoverageError(f"ffprobe produced invalid output for {media_path}")
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    stream_dicts = [s for s in streams if isinstance(s, dict)]
    audio = sum(1 for s in stream_dicts if s.get("codec_type") == "audio")
    seconds = next(
        (d for s in stream_dicts if s.get("codec_type") == "audio" if (d := _positive_seconds(s.get("duration"))) is not None),
        None,
    )
    if seconds is None and stream_dicts:
        seconds = _positive_seconds(stream_dicts[0].get("duration"))
    if seconds is None:
        fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
        seconds = _positive_seconds(fmt.get("duration"))
    if seconds is None:
        raise SpeechCoverageError(f"ffprobe reported no duration for {media_path}")
    return _sec_to_ms(seconds), audio


_SILENCE_RE = re.compile(r"silence_(start|end):\s*([\d.]+)")


def detect_speech_intervals(
    media_path: str,
    duration_ms: int,
    *,
    noise_db: float = -35.0,
    min_silence_s: float = 1.0,
) -> list[Interval]:
    """Estimate speech intervals with silencedetect (complement of silence)."""
    filt = f"silencedetect=noise={noise_db}dB:d={min_silence_s}"
    try:
        proc = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", media_path,
             "-af", filt, "-f", "null", "-"],
            capture_output=True, text=True, timeout=1800, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SpeechCoverageError(f"ffmpeg failed for {media_path}: {error}") from error
    if proc.returncode != 0:
        raise SpeechCoverageError(
            f"ffmpeg failed with exit code {proc.returncode} for {media_path}"
        )
    silences: list[Interval] = []
    cur_ms: int | None = None
    for kind, val in _SILENCE_RE.findall(proc.stderr or ""):
        t_ms = _sec_to_ms(float(val))
        if kind == "start":
            cur_ms = t_ms
        elif kind == "end" and cur_ms is not None:
            silences.append(Interval(cur_ms, t_ms))
            cur_ms = None
    if cur_ms is not None:
        silences.append(Interval(cur_ms, duration_ms))
    return subtract_intervals(
        [Interval(0, duration_ms)], merge_intervals(silences)
    )


def audit_media(
    media_path: str,
    segments: list[Segment],
    **coverage_kwargs,
) -> CoverageReport:
    """Probe duration, detect speech independently, then measure coverage."""
    duration_ms, _audio_count = probe_duration(media_path)
    speech = detect_speech_intervals(media_path, duration_ms)
    return speech_coverage(duration_ms, speech, segments, **coverage_kwargs)
