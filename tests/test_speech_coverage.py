import unittest

from media_distill.speech_coverage import (
    Interval,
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


if __name__ == "__main__":
    unittest.main()
