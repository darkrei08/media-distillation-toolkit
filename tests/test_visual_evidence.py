import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from media_distill.ocr import ocr_image
from media_distill.visual_evidence import (
    VisualEvidenceError,
    contact_sheet,
    dedup_frames,
    detect_scene_changes,
    evidence_record,
    extract_frame,
    frame_average_hash,
    hamming,
    probe_media,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


def _scene_video(path: Path) -> None:
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=1",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=10:d=1",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:r=10:d=1",
        "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0",
        "-c:v", "mpeg4", str(path),
    ]
    subprocess.run(cmd, capture_output=True, timeout=300, check=True)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe not available")
class VisualEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.video = self.root / "scene.mp4"
        _scene_video(self.video)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_probe_media(self) -> None:
        info = probe_media(self.video)
        self.assertEqual((info["width"], info["height"]), (320, 240))
        self.assertAlmostEqual(info["duration_ms"], 3000, delta=500)
        self.assertIsNotNone(info["video_codec"])

    def test_extract_frame_and_hash(self) -> None:
        out = self.root / "frame.jpg"
        rec = extract_frame(self.video, 500, out)
        self.assertTrue(out.is_file())
        self.assertEqual(len(rec["sha256"]), 64)
        self.assertEqual(rec["at_ms"], 500)

    def test_extract_frame_rejects_negative(self) -> None:
        with self.assertRaises(VisualEvidenceError):
            extract_frame(self.video, -1, self.root / "x.jpg")

    def test_contact_sheet(self) -> None:
        out = self.root / "sheet.jpg"
        rec = contact_sheet(self.video, out, every_ms=1000, max_frames=3, cols=3)
        self.assertTrue(out.is_file())
        self.assertEqual(len(rec["sha256"]), 64)

    def test_scene_changes_detected(self) -> None:
        times = detect_scene_changes(self.video, threshold=0.4)
        self.assertGreaterEqual(len(times), 1)
        self.assertTrue(all(0 < t < 3500 for t in times))

    def test_average_hash_dedup_same_color(self) -> None:
        a = self.root / "a.jpg"
        b = self.root / "b.jpg"
        extract_frame(self.video, 500, a)
        extract_frame(self.video, 2500, b)
        ha, hb = frame_average_hash(a), frame_average_hash(b)
        self.assertEqual(hamming(ha, hb), 0)
        kept, dropped = dedup_frames(
            [{"path": str(a), "ahash": ha}, {"path": str(b), "ahash": hb}]
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(dropped), 1)

    def test_evidence_record_contract(self) -> None:
        frame = self.root / "frame.jpg"
        rec = extract_frame(self.video, 500, frame)
        entry = evidence_record(
            creator_id="c1", course_id="k1", video_id="v1", kind="visual-frame",
            artifact_path=frame, start_ms=500, end_ms=500, config={"every": 1},
        )
        self.assertEqual(entry["artifact_sha256"], rec["sha256"])
        self.assertEqual(entry["kind"], "visual-frame")
        self.assertTrue(entry["config_fingerprint"])


class PureDedupTests(unittest.TestCase):
    def test_dedup_keeps_distinct(self) -> None:
        kept, dropped = dedup_frames(
            [{"path": "a", "ahash": 0}, {"path": "b", "ahash": (1 << 64) - 1}],
            max_hamming=10,
        )
        self.assertEqual(len(kept), 2)
        self.assertEqual(dropped, [])


@unittest.skipUnless(HAS_FFMPEG and FONT.is_file() and shutil.which("tesseract"), "ffmpeg/font/tesseract not available")
class OcrTests(unittest.TestCase):
    def test_raw_text_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "text.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "color=c=white:s=640x160:d=1",
                 "-vf", f"drawtext=fontfile={FONT}:text='hello ocr 123':fontsize=48:fontcolor=black:x=20:y=50",
                 "-frames:v", "1", str(img)],
                capture_output=True, timeout=300, check=True,
            )
            result = ocr_image(img)
            self.assertTrue(result["available"], result["error"])
            self.assertIn("hello", result["raw_text"].lower())
            self.assertIn("123", result["raw_text"])
            self.assertIsNotNone(result["image_sha256"])


class OcrMissingBinaryTests(unittest.TestCase):
    def test_missing_image_is_structured_error(self) -> None:
        result = ocr_image(Path("/nonexistent/nope.png"))
        self.assertFalse(result["available"])
        self.assertIsNone(result["raw_text"])
        self.assertIsNotNone(result["error"])


if __name__ == "__main__":
    unittest.main()
