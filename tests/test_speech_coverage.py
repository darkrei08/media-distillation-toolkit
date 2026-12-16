import contextlib
import io
import json
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import media_distill.speech_coverage as sc_module
from media_distill.speech_coverage import (
    Interval,
    SpeechCoverageError,
    Segment,
    merge_intervals,
    speech_coverage,
    subtract_intervals,
    validate_segments,
)

S = 1000  # one second in ms


class TestSpeechCoverage(unittest.TestCase):
    def test_last_timestamp_is_not_coverage(self):
        # 60-minute video, speech everywhere, transcript only covers the
        # first 5 minutes and the last 5: duration coverage would be 100%
        # by last-timestamp logic, speech coverage must be ~17%.
        speech = [Interval(0, 3600 * S)]
        segments = [
            Segment(0, 300 * S, " ".join(["parola"] * 600)),
            Segment(3300 * S, 3600 * S, " ".join(["parola"] * 600)),
        ]
        report = speech_coverage(3600 * S, speech, segments)
        self.assertAlmostEqual(report.coverage_pct, 16.67, places=2)
        self.assertEqual(report.largest_gap_ms, 3000 * S)
        self.assertEqual(len(report.uncovered), 1)
        self.assertEqual(report.uncovered[0].start_ms, 300 * S)
        self.assertEqual(report.uncovered[0].end_ms, 3300 * S)

    def test_full_coverage(self):
        speech = [Interval(0, 120 * S), Interval(180 * S, 300 * S)]
        segments = [
            Segment(0, 120 * S, "a b c"),
            Segment(180 * S, 300 * S, "d e f"),
        ]
        report = speech_coverage(300 * S, speech, segments)
        self.assertEqual(report.coverage_pct, 100.0)
        self.assertEqual(report.largest_gap_ms, 0)
        self.assertEqual(report.uncovered, [])

    def test_silence_is_not_speech(self):
        speech = [Interval(0, 60 * S)]
        segments = [Segment(0, 60 * S, "ciao mondo")]
        report = speech_coverage(600 * S, speech, segments)
        self.assertEqual(report.coverage_pct, 100.0)
        self.assertEqual(report.speech_duration_ms, 60 * S)

    def test_invalid_segments_counted_not_dropped_silently(self):
        segments = [
            Segment(10 * S, 5 * S, "backwards"),
            Segment(0, 10 * S, "   "),
            Segment(20 * S, 30 * S, "ok"),
            Segment(-S, 5 * S, "negative"),
        ]
        valid, invalid = validate_segments(segments)
        self.assertEqual(invalid, 3)
        self.assertEqual(len(valid), 1)

    def test_low_density_window_flagged(self):
        speech = [Interval(0, 120 * S)]
        segments = [Segment(0, 120 * S, "solo due parole")]
        report = speech_coverage(120 * S, speech, segments)
        self.assertEqual(report.coverage_pct, 100.0)
        self.assertTrue(report.low_density_windows)
        self.assertEqual(report.low_density_windows[0]["words"], 3)

    def test_merge_and_subtract(self):
        merged = merge_intervals(
            [Interval(10 * S, 20 * S), Interval(0, 5 * S), Interval(4 * S, 12 * S)]
        )
        self.assertEqual(
            [(i.start_ms, i.end_ms) for i in merged], [(0, 20 * S)]
        )
        gaps = subtract_intervals(
            [Interval(0, 100 * S)],
            [Interval(10 * S, 20 * S), Interval(50 * S, 60 * S)],
        )
        self.assertEqual(
            [(i.start_ms, i.end_ms) for i in gaps],
            [(0, 10 * S), (20 * S, 50 * S), (60 * S, 100 * S)],
        )

    def test_no_speech_means_zero_not_pass(self):
        report = speech_coverage(100 * S, [], [Segment(0, 10 * S, "x")])
        self.assertEqual(report.coverage_pct, 0.0)
        self.assertEqual(report.speech_duration_ms, 0)


class TestSubprocessHardening(unittest.TestCase):
    def _completed(self, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)

    def test_probe_nonzero_exit_raises(self):
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(1, "", "bad")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.probe_duration("x.wav")

    def test_probe_empty_stdout_raises(self):
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(0, "")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.probe_duration("x.wav")

    def test_probe_invalid_json_raises(self):
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(0, "not json")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.probe_duration("x.wav")

    def test_probe_missing_binary_raises_explicit_failure(self):
        with mock.patch.object(sc_module.subprocess, "run", side_effect=FileNotFoundError("ffprobe")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.probe_duration("x.wav")

    def test_probe_prefers_audio_stream_duration_over_format(self):
        payload = {"format": {"duration": "100"}, "streams": [
            {"codec_type": "video", "duration": "100"},
            {"codec_type": "audio", "duration": "10.5"}]}
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(0, json.dumps(payload))):
            duration_ms, audio_count = sc_module.probe_duration("x.mkv")
        self.assertEqual(duration_ms, 10500)
        self.assertEqual(audio_count, 1)

    def test_probe_prefers_first_stream_duration(self):
        payload = {"format": {"duration": "100"}, "streams": [{"duration": "10"}]}
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(0, json.dumps(payload))):
            duration_ms, _ = sc_module.probe_duration("x.wav")
        self.assertEqual(duration_ms, 10 * S)

    def test_detect_speech_nonzero_exit_raises_not_full_span(self):
        with mock.patch.object(sc_module.subprocess, "run", return_value=self._completed(1, "", "")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.detect_speech_intervals("x.wav", 100 * S)

    def test_detect_speech_missing_binary_raises_explicit_failure(self):
        with mock.patch.object(sc_module.subprocess, "run", side_effect=FileNotFoundError("ffmpeg")):
            with self.assertRaises(SpeechCoverageError):
                sc_module.detect_speech_intervals("x.wav", 100 * S)


class TestNormalizationAndDisposition(unittest.TestCase):
    def test_negative_and_out_of_range_speech_intervals_normalized(self):
        speech = [Interval(-10 * S, 50 * S), Interval(80 * S, 150 * S),
                  Interval(60 * S, 40 * S), Interval(90 * S, 90 * S)]
        report = speech_coverage(100 * S, speech, [Segment(0, 100 * S, "a b")])
        self.assertEqual(report.speech_duration_ms, 70 * S)
        self.assertEqual(report.coverage_pct, 100.0)
        self.assertEqual(report.uncovered, [])

    def test_segment_end_beyond_duration_clamped_consistently(self):
        report = speech_coverage(100 * S, [Interval(0, 100 * S)], [Segment(50 * S, 200 * S, "x")])
        self.assertEqual(report.covered_speech_ms, 50 * S)
        self.assertEqual([(i.start_ms, i.end_ms) for i in report.uncovered], [(0, 50 * S)])

    def test_no_speech_disposition(self):
        report = speech_coverage(100 * S, [], [Segment(0, 10 * S, "x")])
        self.assertEqual(report.disposition, "no_speech")
        self.assertEqual(report.to_dict()["disposition"], "no_speech")

    def test_speech_disposition_ok(self):
        report = speech_coverage(100 * S, [Interval(0, 100 * S)], [Segment(0, 100 * S, "x")])
        self.assertEqual(report.disposition, "ok")
        self.assertEqual(report.to_dict()["disposition"], "ok")

    def test_straddling_segment_words_counted_once_by_start_window(self):
        words = " ".join(["parola"] * 10)
        report = speech_coverage(120 * S, [Interval(0, 120 * S)], [Segment(50 * S, 70 * S, words)])
        self.assertEqual([w["words"] for w in report.low_density_windows], [10, 0])
        self.assertEqual(sum(w["words"] for w in report.low_density_windows), 10)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestCliAuditSpeech(unittest.TestCase):
    def test_audit_speech_on_tiny_fixture(self):
        from media_distill.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav_path = root / "tiny.wav"
            with wave.open(str(wav_path), "wb") as wav:
                wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(8000)
                frames = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 8000))) for i in range(8000))
                wav.writeframes(frames)
            transcript_path = root / "transcript.json"
            transcript_path.write_text(json.dumps({"segments": [{"start_ms": 0, "end_ms": 1000, "text": "ciao mondo"}]}), encoding="utf-8")
            out_path = root / "report.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = main(["audit-speech", str(wav_path), "--transcript", str(transcript_path), "--output", str(out_path)])
            self.assertEqual(rc, 0)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(stdout.getvalue()), report)
            self.assertGreaterEqual(report["audio_duration_ms"], 900)
            self.assertLessEqual(report["audio_duration_ms"], 1100)
            self.assertEqual(report["disposition"], "ok")
            self.assertEqual(report["media"], "tiny.wav")
            self.assertEqual(report["coverage_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
