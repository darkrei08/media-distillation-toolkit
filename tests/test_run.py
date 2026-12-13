import json
import re
import tempfile
import unittest
from pathlib import Path

from media_distill.cli import main

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

SRT_ONE = (
    "1\n"
    "00:00:01,000 --> 00:00:04,000\n"
    "Hello world\n"
    "\n"
    "2\n"
    "00:00:05,000 --> 00:00:08,000\n"
    "Second cue\n"
)


def _project(root: Path, *, with_second: bool = True) -> Path:
    proj = root / "proj"
    (proj / "input").mkdir(parents=True)
    (proj / "manifests").mkdir(parents=True)
    videos = [
        {
            "id": "VIDONE12345",
            "title": "One",
            "url": "https://www.youtube.com/watch?v=VIDONE12345",
        },
        {
            "id": "VIDTWO12345",
            "title": "Two",
            "url": "https://www.youtube.com/watch?v=VIDTWO12345",
        },
    ]
    manifest = {
        "source_url": "https://www.youtube.com/playlist?list=PLtest",
        "videos": videos,
    }
    (proj / "manifests" / "playlist.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (proj / "input" / "VIDONE12345.it.srt").write_text(SRT_ONE, encoding="utf-8")
    if with_second:
        (proj / "input" / "VIDTWO12345.it.srt").write_text(SRT_ONE, encoding="utf-8")
    return proj


def _statuses(proj: Path) -> list[str]:
    summary = json.loads((proj / "manifests" / "last-run.json").read_text(encoding="utf-8"))
    return [r["status"] for r in summary["results"]]


class RunCommandTests(unittest.TestCase):
    def test_batch_outputs_citations_and_cache_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _project(Path(tmp))

            self.assertEqual(main(["run", str(proj)]), 0)

            transcript = json.loads(
                (proj / "transcripts" / "VIDONE12345.it.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(transcript["segments"]), 2)

            out_dir = proj / "distilled" / "VIDONE12345.it"
            segments = json.loads((out_dir / "segments.json").read_text(encoding="utf-8"))
            self.assertEqual(len(segments["records"]), 2)

            citations = json.loads((out_dir / "citations.json").read_text(encoding="utf-8"))
            self.assertTrue(_HEX64.match(citations["transcript_timed_hash"]))
            self.assertTrue(_HEX64.match(citations["processing_fingerprint"]))
            self.assertEqual(len(citations["citations"]), 2)
            for citation in citations["citations"]:
                self.assertTrue(_HEX64.match(citation["segment_id"]))
                self.assertTrue(citation["natural_key"].endswith("VIDONE12345"))

            self.assertIn("Hello world", (out_dir / "notes.md").read_text(encoding="utf-8"))
            self.assertTrue((out_dir / "cache.json").exists())
            self.assertEqual(_statuses(proj), ["done", "done"])

            # Second run: cache hits, nothing reprocessed.
            self.assertEqual(main(["run", str(proj)]), 0)
            self.assertEqual(_statuses(proj), ["skipped", "skipped"])

            # Changed input invalidates only that video's cache entry.
            changed = SRT_ONE.replace("Hello world", "Hello changed world")
            (proj / "input" / "VIDONE12345.it.srt").write_text(changed, encoding="utf-8")
            self.assertEqual(main(["run", str(proj)]), 0)
            self.assertEqual(_statuses(proj), ["done", "skipped"])

    def test_missing_subtitles_marks_error_and_continues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _project(Path(tmp), with_second=False)

            self.assertEqual(main(["run", str(proj)]), 1)
            self.assertEqual(_statuses(proj), ["done", "error"])
            self.assertTrue((proj / "distilled" / "VIDONE12345.it" / "notes.md").exists())

    def test_rejects_non_slug_project(self) -> None:
        self.assertEqual(main(["run", "a/b"]), 1)


if __name__ == "__main__":
    unittest.main()


class DoctorTests(unittest.TestCase):
    def test_doctor_emits_json_report(self) -> None:
        import io
        import json as _json
        from contextlib import redirect_stdout

        from media_distill.cli import main

        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(["doctor"])
        report = _json.loads(out.getvalue().strip())
        for tool in ("ffmpeg", "ffprobe", "tesseract", "yt-dlp"):
            self.assertIn(tool, report)
            self.assertIn("path", report[tool])
        self.assertIn(rc, (0, 1))
