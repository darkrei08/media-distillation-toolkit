import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from media_distill.cli import main as cli_main
from media_distill.course_sync import generate_docs, main as course_sync_main, topic_for

SRT = (
    "1\n"
    "00:00:01,000 --> 00:00:04,000\n"
    "Hello world\n"
    "\n"
    "2\n"
    "00:00:05,000 --> 00:00:08,000\n"
    "Second cue\n"
)

V1 = "VIDONE12345"
V2 = "VIDTWO12345"


def _project(root: Path) -> Path:
    proj = root / "proj"
    (proj / "input").mkdir(parents=True)
    (proj / "manifests").mkdir(parents=True)
    manifest = {
        "source_url": "https://www.youtube.com/playlist?list=PLtest",
        "videos": [
            {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"},
            {"id": V2, "title": "Nested Task resources", "url": f"https://www.youtube.com/watch?v={V2}"},
        ],
    }
    (proj / "manifests" / "playlist.json").write_text(json.dumps(manifest), encoding="utf-8")
    (proj / "input" / f"{V1}.it.srt").write_text(SRT, encoding="utf-8")
    (proj / "input" / f"{V2}.it.srt").write_text(SRT, encoding="utf-8")
    return proj


def _repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "sources").mkdir(parents=True)
    (repo / "distillations").mkdir(parents=True)
    existing = [{
        "id": V1,
        "title": "Foundations",
        "url": f"https://www.youtube.com/watch?v={V1}",
        "source": "https://www.youtube.com/playlist?list=PLtest",
        "topic": "foundations/architecture",
        "evidence_status": "metadata-verified",
    }]
    (repo / "sources" / "playlist.json").write_text(json.dumps(existing), encoding="utf-8")
    (repo / "distillations" / "practices.md").write_text("# Practices\n\n## Verification rule\n", encoding="utf-8")
    (repo / "README.md").write_text("Dataset records 11 verified playlist entries.\n", encoding="utf-8")
    return repo


_TOPIC_CONFIG = {
    "topics": [
        {"any_of": ["route guard"], "topic": "frontend auth/route guards", "docs": []},
        {"all_of": ["vue 3", "login"], "topic": "frontend auth/route guards", "docs": []},
        {"any_of": ["nested"], "topic": "nested resources", "docs": []},
    ],
    "default_topic": "lesson",
    "default_docs": [],
}


class TopicForTests(unittest.TestCase):
    def test_route_guard_wins_over_route_keyword(self) -> None:
        topic, _docs = topic_for("Login e Registrazione Vue 3 + Route Guard", _TOPIC_CONFIG)
        self.assertEqual(topic, "frontend auth/route guards")

    def test_nested_resources(self) -> None:
        topic, _docs = topic_for("Task e Nested Resources relazioni complesse", _TOPIC_CONFIG)
        self.assertEqual(topic, "nested resources")


class GenerateDocsTests(unittest.TestCase):
    def test_merge_skip_unchanged_and_regenerate_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _project(root)
            repo = _repo(root)
            config = {"topics": [{"any_of": ["nested"], "topic": "nested resources", "docs": []}], "default_topic": "lesson", "default_docs": []}
            self.assertEqual(cli_main(["run", str(proj)]), 0)

            summary = generate_docs(repo, proj, playlist_url="https://www.youtube.com/playlist?list=PLtest", config=config, retrieval_date="2026-12-13")
            self.assertEqual(summary["entries"], 2)
            self.assertEqual(summary["notes_written"], 2)

            merged = json.loads((repo / "sources" / "playlist.json").read_text(encoding="utf-8"))
            self.assertEqual([e["id"] for e in merged], [V1, V2])
            self.assertEqual(merged[0]["topic"], "foundations/architecture")
            self.assertEqual(merged[1]["topic"], "nested resources")

            notes = sorted((repo / "distillations" / "videos").glob("*.md"))
            self.assertEqual(len(notes), 2)
            self.assertEqual(notes[0].name, f"{V1.lower()}.md")
            digest = hashlib.sha256(SRT.encode("utf-8")).hexdigest()
            self.assertIn(digest, notes[0].read_text(encoding="utf-8"))
            self.assertIn("2 verified playlist entries", (repo / "README.md").read_text(encoding="utf-8"))

            again = generate_docs(repo, proj, playlist_url="https://www.youtube.com/playlist?list=PLtest", config=config, retrieval_date="2026-12-14")
            self.assertEqual(again["notes_written"], 0)
            self.assertEqual(again["notes_skipped"], 2)

            changed = SRT.replace("Hello world", "Hello changed world")
            (proj / "input" / f"{V1}.it.srt").write_text(changed, encoding="utf-8")
            self.assertEqual(cli_main(["run", str(proj)]), 0)
            third = generate_docs(repo, proj, playlist_url="https://www.youtube.com/playlist?list=PLtest", config=config, retrieval_date="2026-12-15")
            self.assertEqual(third["notes_written"], 1)
            self.assertEqual(third["notes_skipped"], 1)


def _gate_file(root: Path, **overrides: object) -> Path:
    record = {
        "source_url": "https://www.youtube.com/playlist?list=PLtest",
        "rights_basis": "own_or_controlled",
        "rights_evidence_ref": "operator-declaration-2026",
        "platform_terms_status": "compatible",
        "consent_recorded_at": "2026-01-01T00:00:00Z",
        "actor_role": "operator",
        "intended_use": "publication",
        "expires_at": "2030-01-01T00:00:00Z",
    }
    record.update(overrides)
    path = root / "gate.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


class GateTests(unittest.TestCase):
    def test_missing_gate_file_denies_before_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc = course_sync_main([
                "--repo", str(root / "repo"),
                "--gate", str(root / "absent.json"),
                "--playlist", "https://www.youtube.com/playlist?list=PLtest",
            ])
            self.assertEqual(rc, 1)

    def test_gate_with_wrong_scope_denies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gate = _gate_file(root, source_url="https://www.youtube.com/watch?v=other")
            rc = course_sync_main([
                "--repo", str(root / "repo"),
                "--gate", str(gate),
                "--playlist", "https://www.youtube.com/playlist?list=PLtest",
            ])
            self.assertEqual(rc, 1)

    def test_valid_gate_passes_to_fetch_stage(self) -> None:
        # Synthetic fetch failure: proves a valid gate reaches the fetch
        # stage (rc 1 from the error path) without any network access.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gate = _gate_file(root)
            with mock.patch(
                "media_distill.course_sync.fetch_entries",
                side_effect=ValueError("synthetic fetch failure"),
            ) as fetch:
                rc = course_sync_main([
                    "--repo", str(root / "repo"),
                    "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                ])
            self.assertEqual(rc, 1)
            fetch.assert_called_once()


class AsrFallbackTests(unittest.TestCase):
    def test_fetch_subs_uses_cookies_first_when_configured(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            entry = {"id": V1, "title": "t", "url": f"https://www.youtube.com/watch?v={V1}"}
            seen: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                seen.append(cmd)
                (dest / f"{V1}.it.srt").write_text(SRT, encoding="utf-8")
                return mock.Mock(returncode=0, stdout="", stderr="")

            from media_distill import course_sync as cs

            with mock.patch.dict(os.environ, {"COURSE_COOKIES_PATH": "/tmp/cookies.txt"}), \
                mock.patch("media_distill.course_sync.subprocess.run", side_effect=fake_run):
                got = cs.fetch_subs(entry, dest)
            self.assertEqual(got, dest / f"{V1}.it.srt")
            self.assertIn("--cookies", seen[0])
            self.assertEqual(seen[0][seen[0].index("--cookies") + 1], "/tmp/cookies.txt")

    def test_fetch_subs_falls_back_to_android_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            entry = {"id": V1, "title": "t", "url": f"https://www.youtube.com/watch?v={V1}"}

            def fake_run(cmd, **kwargs):
                if "--extractor-args" in cmd:
                    (dest / f"{V1}.it.srt").write_text(SRT, encoding="utf-8")
                    return mock.Mock(returncode=0, stdout="", stderr="")
                return mock.Mock(returncode=1, stdout="", stderr="ERROR: Sign in to confirm you're not a bot")

            from media_distill import course_sync as cs

            with mock.patch("media_distill.course_sync.subprocess.run", side_effect=fake_run):
                got = cs.fetch_subs(entry, dest)
            self.assertEqual(got, dest / f"{V1}.it.srt")

    def test_transcribe_audio_uses_unified_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "VIDONE12345.m4a"
            audio.write_bytes(b"fake")
            target = root / "VIDONE12345.asr.srt"
            seen: dict = {}

            def fake_adapter(audio_path, output_path, cmd):
                seen["cmd"] = cmd
                Path(output_path).write_text('{"segments": []}', encoding="utf-8")
                return {"segments": [{"start": 0.0, "end": 1.5, "text": "ciao"}, {"start": 1.5, "text": "mondo"}]}

            from media_distill import course_sync as cs

            with mock.patch("media_distill.course_sync.transcribe_audio", side_effect=fake_adapter):
                cs._transcribe_audio(audio, target, language="it")
            self.assertTrue(any("faster_whisper_adapter.py" in p for p in seen["cmd"]))
            self.assertIn("--language", seen["cmd"])
            text = target.read_text(encoding="utf-8")
            self.assertIn("00:00:00,000 --> 00:00:01,500", text)
            self.assertIn("ciao", text)
            self.assertIn("mondo", text)

    def test_main_transcribes_when_subtitles_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            gate = _gate_file(root, source_url="https://www.youtube.com/playlist?list=PLtest")
            entry = {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"}

            def fake_transcribe(audio_path: Path, srt_path: Path, language: str | None = None) -> None:
                srt_path.write_text(SRT, encoding="utf-8")

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=[entry]), \
                mock.patch("media_distill.course_sync.fetch_subs", return_value=None), \
                mock.patch("media_distill.course_sync.fetch_audio", return_value=Path("audio.m4a")), \
                mock.patch("media_distill.course_sync._transcribe_audio", side_effect=fake_transcribe):
                rc = course_sync_main([
                    "--repo", str(repo),
                    "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 0)
            notes = sorted((repo / "distillations" / "videos").glob("*.md"))
            self.assertEqual(len(notes), 1)


class CatalogIntegrityTests(unittest.TestCase):
    def _catalog(self, repo: Path) -> list[dict]:
        return json.loads((repo / "sources" / "playlist.json").read_text(encoding="utf-8"))

    def test_partial_acquisition_keeps_all_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _repo(root)
            gate = _gate_file(root)
            entries = [
                {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"},
                {"id": V2, "title": "Nested Task resources", "url": f"https://www.youtube.com/watch?v={V2}"},
            ]

            def fake_subs(entry, dest, **kwargs):
                if entry["id"] == V1:
                    path = dest / f"{V1}.it.srt"
                    path.write_text(SRT, encoding="utf-8")
                    return path
                return None

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=entries), \
                mock.patch("media_distill.course_sync.fetch_subs", side_effect=fake_subs), \
                mock.patch("media_distill.course_sync.fetch_audio", return_value=None):
                rc = course_sync_main([
                    "--repo", str(repo), "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 0)
            catalog = self._catalog(repo)
            self.assertEqual([e["id"] for e in catalog], [V1, V2])
            by_id = {e["id"]: e for e in catalog}
            self.assertEqual(by_id[V1]["transcript_origin"], "downloaded")
            self.assertEqual(by_id[V1]["state"], "distilled")
            self.assertEqual(by_id[V2]["state"], "pending_transcription")
            notes = sorted((repo / "distillations" / "videos").glob("*.md"))
            self.assertEqual([n.name for n in notes], [f"{V1.lower()}.md"])

    def test_failed_run_does_not_regenerate_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _repo(root)
            (repo / "distillations" / "course-map.md").write_text("SENTINEL\n", encoding="utf-8")
            gate = _gate_file(root)
            entry = {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"}

            def fake_subs(entry_, dest, **kwargs):
                path = dest / f"{V1}.it.srt"
                path.write_text(SRT, encoding="utf-8")
                return path

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=[entry]), \
                mock.patch("media_distill.course_sync.fetch_subs", side_effect=fake_subs), \
                mock.patch("media_distill.cli.main", return_value=1):
                rc = course_sync_main([
                    "--repo", str(repo), "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 1)
            self.assertEqual(
                (repo / "distillations" / "course-map.md").read_text(encoding="utf-8"), "SENTINEL\n"
            )
            self.assertEqual([e["id"] for e in self._catalog(repo)], [V1])

    def test_asr_provenance_labelled_in_note_and_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _repo(root)
            gate = _gate_file(root)
            entry = {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"}

            def fake_transcribe(audio_path: Path, srt_path: Path, language: str | None = None) -> None:
                srt_path.write_text(SRT, encoding="utf-8")

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=[entry]), \
                mock.patch("media_distill.course_sync.fetch_subs", return_value=None), \
                mock.patch("media_distill.course_sync.fetch_audio", return_value=Path("audio.m4a")), \
                mock.patch("media_distill.course_sync._transcribe_audio", side_effect=fake_transcribe):
                rc = course_sync_main([
                    "--repo", str(repo), "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 0)
            by_id = {e["id"]: e for e in self._catalog(repo)}
            self.assertEqual(by_id[V1]["transcript_origin"], "asr")
            note = (repo / "distillations" / "videos" / f"{V1.lower()}.md").read_text(encoding="utf-8")
            self.assertIn("NOT creator captions", note)
            self.assertIn("asr", note)

    def test_publication_not_authorized_skips_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _repo(root)
            gate = _gate_file(root, intended_use="internal")
            entry = {"id": V1, "title": "Foundations", "url": f"https://www.youtube.com/watch?v={V1}"}

            def fake_subs(entry_, dest, **kwargs):
                path = dest / f"{V1}.it.srt"
                path.write_text(SRT, encoding="utf-8")
                return path

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=[entry]), \
                mock.patch("media_distill.course_sync.fetch_subs", side_effect=fake_subs), \
                mock.patch("media_distill.cli.main", return_value=0):
                rc = course_sync_main([
                    "--repo", str(repo), "--gate", str(gate),
                    "--playlist", "https://www.youtube.com/playlist?list=PLtest",
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 3)
            self.assertFalse((repo / "distillations" / "course-map.md").exists())
            self.assertEqual([e["id"] for e in self._catalog(repo)], [V1])

    def test_fetch_subs_skips_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            existing = dest / f"{V1}.it.srt"
            existing.write_text(SRT, encoding="utf-8")
            from media_distill import course_sync as cs

            with mock.patch("media_distill.course_sync.subprocess.run") as run:
                got = cs.fetch_subs({"id": V1, "title": "t", "url": "u"}, dest)
            run.assert_not_called()
            self.assertEqual(got, existing)

    def test_fetch_entries_uses_cookies_first(self) -> None:
        import os

        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            payload = json.dumps({"entries": [{"id": V1, "title": "T", "webpage_url": "u"}]})
            return mock.Mock(returncode=0, stdout=payload, stderr="")

        from media_distill import course_sync as cs

        with mock.patch.dict(os.environ, {"COURSE_COOKIES_PATH": "/tmp/cookies.txt"}), \
            mock.patch("media_distill.course_sync.subprocess.run", side_effect=fake_run):
            entries = cs.fetch_entries("https://www.youtube.com/playlist?list=PLtest")
        self.assertEqual(entries[0]["id"], V1)
        self.assertIn("--cookies", calls[0])


class GenericConfigTests(unittest.TestCase):
    def test_unrelated_creator_course_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            (repo / "sources").mkdir(parents=True)
            (repo / "distillations").mkdir(parents=True)
            config_path = root / "course.json"
            config_path.write_text(json.dumps({
                "playlist_url": "https://www.youtube.com/playlist?list=PLcook",
                "languages": ["en"],
                "topics": [{"any_of": ["pasta"], "topic": "fresh pasta", "docs": []}],
                "default_topic": "lesson",
                "default_docs": [],
            }), encoding="utf-8")
            gate = _gate_file(root, source_url="https://www.youtube.com/playlist?list=PLcook")
            entry = {"id": "COOK0000001", "title": "Fresh pasta at home", "url": "https://www.youtube.com/watch?v=COOK0000001"}

            def fake_subs(entry_, dest, **kwargs):
                path = dest / "COOK0000001.en.srt"
                path.write_text(SRT, encoding="utf-8")
                return path

            with mock.patch("media_distill.course_sync.fetch_entries", return_value=[entry]), \
                mock.patch("media_distill.course_sync.fetch_subs", side_effect=fake_subs):
                rc = course_sync_main([
                    "--repo", str(repo), "--gate", str(gate),
                    "--course-config", str(config_path),
                    "--workdir", str(root / "work"),
                ])
            self.assertEqual(rc, 0)
            blob = ""
            for rel in ("sources/playlist.json", "distillations/course-map.md", "distillations/glossary.md"):
                blob += (repo / rel).read_text(encoding="utf-8")
            for note in (repo / "distillations" / "videos").glob("*.md"):
                blob += note.read_text(encoding="utf-8")
            self.assertIn("fresh pasta", blob)
            for forbidden in ("Laravel", "Vue", "FreelanceDesk", "PLHG2hvLRbYZI", "Sanctum", "Pinia"):
                self.assertNotIn(forbidden, blob)

    def test_missing_playlist_and_config_errors_before_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gate = _gate_file(root)
            with mock.patch("media_distill.course_sync.fetch_entries") as fetch:
                rc = course_sync_main([
                    "--repo", str(root / "repo"), "--gate", str(gate),
                ])
            self.assertEqual(rc, 1)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
