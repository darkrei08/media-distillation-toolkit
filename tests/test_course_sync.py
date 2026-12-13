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


class TopicForTests(unittest.TestCase):
    def test_route_guard_wins_over_route_keyword(self) -> None:
        topic, _docs = topic_for("Login e Registrazione Vue 3 + Route Guard")
        self.assertEqual(topic, "frontend auth/route guards")

    def test_nested_resources(self) -> None:
        topic, _docs = topic_for("Task e Nested Resources relazioni complesse")
        self.assertEqual(topic, "nested resources")


class GenerateDocsTests(unittest.TestCase):
    def test_merge_skip_unchanged_and_regenerate_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _project(root)
            repo = _repo(root)
            self.assertEqual(cli_main(["run", str(proj)]), 0)

            summary = generate_docs(repo, proj, retrieval_date="2026-12-13")
            self.assertEqual(summary["entries"], 2)
            self.assertEqual(summary["notes_written"], 2)

            merged = json.loads((repo / "sources" / "playlist.json").read_text(encoding="utf-8"))
            self.assertEqual([e["id"] for e in merged], [V1, V2])
            self.assertEqual(merged[0]["topic"], "foundations/architecture")
            self.assertEqual(merged[1]["topic"], "nested resources")

            notes = sorted((repo / "distillations" / "videos").glob("*.md"))
            self.assertEqual(len(notes), 2)
            self.assertTrue(notes[0].name.startswith("01-foundations-architecture"))
            digest = hashlib.sha256(SRT.encode("utf-8")).hexdigest()
            self.assertIn(digest, notes[0].read_text(encoding="utf-8"))
            self.assertIn("2 verified playlist entries", (repo / "README.md").read_text(encoding="utf-8"))

            again = generate_docs(repo, proj, retrieval_date="2026-12-14")
            self.assertEqual(again["notes_written"], 0)
            self.assertEqual(again["notes_skipped"], 2)

            changed = SRT.replace("Hello world", "Hello changed world")
            (proj / "input" / f"{V1}.it.srt").write_text(changed, encoding="utf-8")
            self.assertEqual(cli_main(["run", str(proj)]), 0)
            third = generate_docs(repo, proj, retrieval_date="2026-12-15")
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


if __name__ == "__main__":
    unittest.main()
