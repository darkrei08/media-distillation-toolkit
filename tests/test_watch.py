import json
import tempfile
import unittest
from pathlib import Path

from media_distill.cli import main

SRT_ONE = (
    "1\n"
    "00:00:01,000 --> 00:00:04,000\n"
    "Hello world\n"
    "\n"
    "2\n"
    "00:00:05,000 --> 00:00:08,000\n"
    "Second cue\n"
)

OLD_ID = "OLDVIDEO123"
NEW_ID = "NEWVIDEO123"
PEND_ID = "PENDVIDEO12"


def _lesson(course: Path, dirname: str, vid: str, *, srt: bool = True) -> Path:
    lesson = course / dirname
    lesson.mkdir(parents=True)
    (lesson / f"Lesson [{vid}].mp4").write_bytes(b"fake-mp4")
    if srt:
        (lesson / f"Lesson [{vid}].it.srt").write_text(SRT_ONE, encoding="utf-8")
    info = {
        "id": vid,
        "title": f"Lesson {vid}",
        "webpage_url": f"https://www.youtube.com/watch?v={vid}",
    }
    (lesson / f"Lesson [{vid}].info.json").write_text(json.dumps(info), encoding="utf-8")
    return lesson


def _world(root: Path) -> tuple[Path, Path]:
    media_root = root / "media"
    proj = media_root / "projects" / "proj"
    (proj / "input").mkdir(parents=True)
    (proj / "manifests").mkdir(parents=True)
    manifest = {
        "source_url": "https://www.youtube.com/playlist?list=PLtest",
        "videos": [
            {
                "id": OLD_ID,
                "title": "Old lesson",
                "url": f"https://www.youtube.com/watch?v={OLD_ID}",
            }
        ],
    }
    (proj / "manifests" / "playlist.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (proj / "input" / f"{OLD_ID}.it.srt").write_text(SRT_ONE, encoding="utf-8")

    course = media_root / "Corso X"
    _lesson(course, "2026-01-01 Lesson One", OLD_ID)
    _lesson(course, "2026-01-02 Lesson Two", NEW_ID)
    _lesson(course, "2026-01-03 Lesson Three", PEND_ID, srt=False)
    return media_root, proj


def _manifest_ids(proj: Path) -> list[str]:
    manifest = json.loads((proj / "manifests" / "playlist.json").read_text(encoding="utf-8"))
    return [v["id"] for v in manifest["videos"]]


class WatchCommandTests(unittest.TestCase):
    def test_dry_run_reports_without_importing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_root, proj = _world(Path(tmp))

            rc = main(
                ["watch", str(proj), "--media-root", str(media_root), "--dry-run"]
            )

            self.assertEqual(rc, 0)
            self.assertEqual(_manifest_ids(proj), [OLD_ID])
            self.assertFalse((proj / "input" / f"{NEW_ID}.mp4").exists())
            self.assertFalse((proj / "distilled" / f"{NEW_ID}.it").exists())

    def test_watch_imports_new_video_and_distills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_root, proj = _world(Path(tmp))

            rc = main(["watch", str(proj), "--media-root", str(media_root)])

            self.assertEqual(rc, 0)
            self.assertEqual(_manifest_ids(proj), [OLD_ID, NEW_ID])
            self.assertTrue((proj / "input" / f"{NEW_ID}.mp4").is_file())
            self.assertTrue((proj / "input" / f"{NEW_ID}.it.srt").is_file())
            citations = proj / "distilled" / f"{NEW_ID}.it" / "citations.json"
            self.assertTrue(citations.is_file())
            summary = json.loads(
                (proj / "manifests" / "last-run.json").read_text(encoding="utf-8")
            )
            by_id = {r["id"]: r["status"] for r in summary["results"]}
            self.assertEqual(by_id[NEW_ID], "done")

    def test_watch_rejects_non_slug_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_root, _proj = _world(Path(tmp))
            rc = main(["watch", "a/b", "--media-root", str(media_root)])
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
