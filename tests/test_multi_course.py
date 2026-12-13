import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from media_distill.cli import main as cli_main
from media_distill.course_sync import HUMAN_EDITED_MARKER, _note_filename, generate_docs

SRT = "1\n00:00:00,000 --> 00:00:01,000\nHello world\n\n2\n00:00:01,000 --> 00:00:02,000\nSecond line\n"


def _project(root: Path, slug: str, videos: list[dict]) -> Path:
    proj = root / slug
    (proj / "input").mkdir(parents=True)
    (proj / "manifests").mkdir(parents=True)
    (proj / "manifests" / "playlist.json").write_text(
        json.dumps({"source_url": "https://www.youtube.com/playlist?list=PLtest", "videos": videos}),
        encoding="utf-8",
    )
    for video in videos:
        if video.get("_has_srt", True):
            (proj / "input" / f"{video['id']}.it.srt").write_text(SRT, encoding="utf-8")
    return proj


def _video(vid: str, title: str = "Lesson", has_srt: bool = True) -> dict:
    video = {"id": vid, "title": title, "url": f"https://www.youtube.com/watch?v={vid}"}
    if not has_srt:
        video["_has_srt"] = False
        video["state"] = "pending_transcription"
        video["transcript_origin"] = "none"
    return video


class MultiCourseTests(unittest.TestCase):
    def test_two_courses_isolated_through_reorder_partial_and_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            proj_a = _project(root, "proj-a", [_video("AAAA0000001", "Alpha one"), _video("AbC12345X", "Alpha two")])
            proj_b = _project(root, "proj-b", [_video("BBBB0000001", "Beta one"), _video("aBc12345X", "Beta two")])
            for proj in (proj_a, proj_b):
                self.assertEqual(cli_main(["run", str(proj)]), 0)
            cfg_a = {"course_id": "alpha"}
            cfg_b = {"course_id": "beta"}
            url_a = "https://www.youtube.com/playlist?list=PLA"
            url_b = "https://www.youtube.com/playlist?list=PLB"

            summary_a = generate_docs(repo, proj_a, playlist_url=url_a, config=cfg_a, retrieval_date="2026-12-13")
            self.assertEqual(summary_a["notes_written"], 2)
            summary_b = generate_docs(repo, proj_b, playlist_url=url_b, config=cfg_b, retrieval_date="2026-12-13")
            self.assertEqual(summary_b["notes_written"], 2)

            catalog = json.loads((repo / "catalog" / "sources.json").read_text(encoding="utf-8"))
            self.assertEqual(len(catalog["sources"]), 4)
            memberships = {(m["course_id"], m["source_key"]) for m in catalog["memberships"]}
            self.assertEqual(len(memberships), 4)
            self.assertIn(("alpha", "youtube:AAAA0000001"), memberships)
            self.assertIn(("beta", "youtube:aBc12345X"), memberships)

            alpha_lessons = sorted(p.name for p in (repo / "courses" / "alpha" / "lessons").glob("*.md"))
            beta_lessons = sorted(p.name for p in (repo / "courses" / "beta" / "lessons").glob("*.md"))
            self.assertEqual(alpha_lessons, sorted(_note_filename(v) for v in ("AAAA0000001", "AbC12345X")))
            self.assertEqual(beta_lessons, sorted(_note_filename(v) for v in ("BBBB0000001", "aBc12345X")))
            # Case-only-different ids never collide on the canonically-cased
            # stem (hash suffix differs), even on case-insensitive filesystems.
            self.assertNotEqual(_note_filename("AbC12345X"), _note_filename("aBc12345X"))

            alpha_readme_before = (repo / "courses" / "alpha" / "course-map.md").read_bytes()
            alpha_playlist_before = (repo / "courses" / "alpha" / "sources" / "playlist.json").read_bytes()

            # Reorder course B only; alpha must stay byte-identical.
            manifest_b = json.loads((proj_b / "manifests" / "playlist.json").read_text(encoding="utf-8"))
            manifest_b["videos"] = list(reversed(manifest_b["videos"]))
            (proj_b / "manifests" / "playlist.json").write_text(json.dumps(manifest_b), encoding="utf-8")
            generate_docs(repo, proj_b, playlist_url=url_b, config=cfg_b, retrieval_date="2026-12-13")
            self.assertEqual((repo / "courses" / "alpha" / "course-map.md").read_bytes(), alpha_readme_before)
            self.assertEqual((repo / "courses" / "alpha" / "sources" / "playlist.json").read_bytes(), alpha_playlist_before)
            beta_playlist = json.loads((repo / "courses" / "beta" / "sources" / "playlist.json").read_text(encoding="utf-8"))
            self.assertEqual([e["id"] for e in beta_playlist], ["aBc12345X", "BBBB0000001"])

            # Partial acquisition in B: new entry without subtitles is
            # catalogued as pending, alpha untouched, no note written.
            manifest_b["videos"].append(_video("BBBB0000002", "Beta missing", has_srt=False))
            (proj_b / "manifests" / "playlist.json").write_text(json.dumps(manifest_b), encoding="utf-8")
            generate_docs(repo, proj_b, playlist_url=url_b, config=cfg_b, retrieval_date="2026-12-13")
            catalog = json.loads((repo / "catalog" / "sources.json").read_text(encoding="utf-8"))
            by_key = {s["key"]: s for s in catalog["sources"]}
            self.assertEqual(by_key["youtube:BBBB0000002"]["state"], "pending_transcription")
            self.assertFalse((repo / "courses" / "beta" / "lessons" / _note_filename("BBBB0000002")).exists())
            self.assertEqual((repo / "courses" / "alpha" / "sources" / "playlist.json").read_bytes(), alpha_playlist_before)

            # Restart in a fresh process: alpha still intact and regenerable.
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]);"
                "from pathlib import Path; from media_distill.course_sync import generate_docs;"
                "print(generate_docs(Path(sys.argv[2]), Path(sys.argv[3]), playlist_url=sys.argv[4],"
                " config={'course_id': 'alpha'}, retrieval_date='2026-12-13'))"
            )
            wt = str(Path(__file__).resolve().parent.parent)
            proc = subprocess.run(
                [sys.executable, "-c", code, wt, str(repo), str(proj_a), url_a],
                capture_output=True, text=True, timeout=600, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((repo / "courses" / "alpha" / "sources" / "playlist.json").read_bytes(), alpha_playlist_before)

    def test_human_edited_note_preserved_on_regeneration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            proj = _project(root, "proj", [_video("CCCC0000001", "Course lesson")])
            self.assertEqual(cli_main(["run", str(proj)]), 0)
            cfg = {"course_id": "gamma"}
            url = "https://www.youtube.com/playlist?list=PLG"
            generate_docs(repo, proj, playlist_url=url, config=cfg, retrieval_date="2026-12-13")
            note = repo / "courses" / "gamma" / "lessons" / _note_filename("CCCC0000001")
            edited = note.read_text(encoding="utf-8") + f"\n{HUMAN_EDITED_MARKER}\nHuman correction stays.\n"
            note.write_text(edited, encoding="utf-8")
            (proj / "input" / "CCCC0000001.it.srt").write_text(
                SRT.replace("Hello world", "Completely changed"), encoding="utf-8"
            )
            self.assertEqual(cli_main(["run", str(proj)]), 0)
            summary = generate_docs(repo, proj, playlist_url=url, config=cfg, retrieval_date="2026-12-14")
            self.assertEqual(summary["notes_preserved_human"], 1)
            self.assertEqual(summary["notes_written"], 0)
            self.assertEqual(note.read_text(encoding="utf-8"), edited)

    def test_case_safe_stems(self) -> None:
        self.assertEqual(_note_filename("vidone12345"), "vidone12345.md")
        self.assertNotEqual(_note_filename("AbC12345X"), _note_filename("aBc12345X"))
        self.assertIn("abc12345x-", _note_filename("AbC12345X"))
        with self.assertRaises(ValueError):
            _note_filename("../escape")
        with self.assertRaises(ValueError):
            _note_filename("")
        with self.assertRaises(ValueError):
            _note_filename("*")
        with self.assertRaises(ValueError):
            _note_filename("a*b")


    def test_migrated_numbered_lesson_reused_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            (repo / "courses" / "delta" / "lessons").mkdir(parents=True)
            (repo / "courses" / "delta" / "README.md").write_text("CURATED README SENTINEL\n", encoding="utf-8")
            migrated = repo / "courses" / "delta" / "lessons" / "01-custom-slug.md"
            migrated.write_text(
                "# Lesson\n\n- Video ID: `DDDD0000001`\n\n" + HUMAN_EDITED_MARKER + "\nkeep me\n",
                encoding="utf-8",
            )
            proj = _project(root, "proj-d", [_video("DDDD0000001", "Delta lesson")])
            self.assertEqual(cli_main(["run", str(proj)]), 0)
            cfg = {"course_id": "delta"}
            summary = generate_docs(repo, proj, playlist_url="https://www.youtube.com/playlist?list=PLD",
                                    config=cfg, retrieval_date="2026-12-13")
            self.assertEqual(summary["notes_preserved_human"], 1)
            self.assertEqual(summary["notes_written"], 0)
            self.assertTrue(migrated.is_file())
            self.assertFalse((repo / "courses" / "delta" / "lessons" / _note_filename("DDDD0000001")).exists())
            self.assertEqual((repo / "courses" / "delta" / "README.md").read_text(encoding="utf-8"), "CURATED README SENTINEL\n")
            self.assertTrue((repo / "courses" / "delta" / "course-map.md").is_file())
            course_map = (repo / "courses" / "delta" / "course-map.md").read_text(encoding="utf-8")
            self.assertIn("(lessons/01-custom-slug.md)", course_map)


class AttemptStateTests(unittest.TestCase):
    def test_failed_attempt_preserves_last_success(self) -> None:
        from media_distill.course_sync import _merge_playlist

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            good = {"id": "VIDONE12345", "title": "One", "url": "https://x/1",
                    "state": "transcribed", "transcript_origin": "downloaded",
                    "transcript_hash": "a" * 64, "config_fingerprint": "cfg1"}
            _merge_playlist(repo, [good], "https://pl", {})
            failed = {"id": "VIDONE12345", "title": "One", "url": "https://x/1",
                      "state": "pending_transcription", "transcript_origin": "none",
                      "config_fingerprint": "cfg2"}
            merged = _merge_playlist(repo, [failed], "https://pl", {})
            rec = merged[0]
            self.assertEqual(rec["state"], "pending_transcription")
            self.assertEqual(rec["transcript_hash"], "a" * 64)
            self.assertEqual(rec["last_success_transcript_hash"], "a" * 64)
            self.assertTrue(rec.get("stale"))
            self.assertEqual(rec["transcript_origin"], "downloaded")


if __name__ == "__main__":
    unittest.main()
