"""MD-08 staleness, MD-09 CLI hierarchy, MD-10 semantic, MD-11 code
evidence, MD-13 cross-course index, MD-14 routing, MD-15 second-brain."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from media_distill.cli import main as cli_main
from media_distill.contracts import PROCESSING_STAGES, stage_staleness, validate_evidence
from media_distill.indexes import build_cross_course_index, generate_second_brain_indexes
from media_distill.ocr import extract_code_lines
from media_distill.routing import route_task
from media_distill.semantic import build_semantic_claims

HASH_A = "a" * 64
HASH_B = "b" * 64


def _evidence_index() -> dict:
    return {
        "c" * 64: {"evidence_id": "c" * 64, "kind": "captions", "source_key": "youtube:V1",
                   "schema_version": 1, "artifact_sha256": HASH_A},
        "d" * 64: {"evidence_id": "d" * 64, "kind": "repository_code",
                   "source_key": "github:o/r", "schema_version": 1, "artifact_sha256": HASH_B},
    }


class StageStalenessTests(unittest.TestCase):
    def test_no_change_no_stale(self) -> None:
        entry = {"transcript_hash": HASH_A, "config_fingerprint": "cfg1", "schema_version": 1}
        self.assertEqual(stage_staleness(entry, {"transcript_hash": HASH_A, "config_fingerprint": "cfg1"}), [])

    def test_transcript_change_propagates_forward(self) -> None:
        entry = {"transcript_hash": HASH_A}
        stale = stage_staleness(entry, {"transcript_hash": HASH_B})
        self.assertEqual(stale[0], "transcribed")
        self.assertEqual(stale, list(PROCESSING_STAGES[PROCESSING_STAGES.index("transcribed"):]))

    def test_config_change_stales_from_distilled_and_missing_never_stale(self) -> None:
        entry = {"config_fingerprint": "cfg1"}
        self.assertEqual(stage_staleness(entry, {"config_fingerprint": "cfg2"})[0], "distilled")
        self.assertEqual(stage_staleness(entry, {}), [])


class SemanticTests(unittest.TestCase):
    def test_creator_claim_requires_creator_source(self) -> None:
        claims, errors = build_semantic_claims(
            [{"text": "creator says x", "attribution": "creator", "category": "summary",
              "evidence_ids": ["d" * 64]}], _evidence_index())
        self.assertEqual(claims, [])
        self.assertTrue(any("creator_attribution_without_source" in e for e in errors))

    def test_inference_auto_flagged_and_creator_captions_ok(self) -> None:
        claims, errors = build_semantic_claims([
            {"text": "creator says x", "attribution": "creator", "category": "summary",
             "evidence_ids": ["c" * 64]},
            {"text": "we infer y", "category": "practice", "evidence_ids": ["d" * 64]},
        ], _evidence_index())
        self.assertEqual(errors, [])
        self.assertEqual(claims[1]["attribution"], "inference")
        self.assertIs(claims[1]["inference"], True)

    def test_unknown_category_dropped(self) -> None:
        claims, errors = build_semantic_claims(
            [{"text": "x", "category": "bogus", "evidence_ids": ["c" * 64]}], _evidence_index())
        self.assertEqual(claims, [])
        self.assertTrue(any("unknown_category" in e for e in errors))


class RoutingTests(unittest.TestCase):
    ADV = {"distill": {"model": "ext-model", "effort": "medium", "external_ok": True}}

    def test_private_never_external(self) -> None:
        route = route_task("distill", content_class="private", advisory=self.ADV)
        self.assertEqual(route["execution"], "local")

    def test_public_with_advisory_and_budget_external(self) -> None:
        route = route_task("distill", content_class="public", advisory=self.ADV, budget_ok=True)
        self.assertEqual(route, {"execution": "external", "model": "ext-model",
                                 "effort": "medium", "reason": "advisory_external_ok_public"})

    def test_no_budget_local_and_unknown_task_local(self) -> None:
        self.assertEqual(route_task("distill", content_class="public", advisory=self.ADV,
                                      budget_ok=False)["execution"], "local")
        self.assertEqual(route_task("other", content_class="public", advisory=self.ADV)["execution"], "local")
        with self.assertRaises(ValueError):
            route_task("distill", content_class="secret")


class IndexTests(unittest.TestCase):
    def test_cross_course_merge_and_divergent_preserved(self) -> None:
        index = build_cross_course_index({
            "c1": [{"text": "Use FormRequests for validation", "attribution": "inference"}],
            "c2": [{"text": "Use FormRequests for validation", "attribution": "inference"},
                   {"text": "Use FormRequests for validation always without exceptions", "attribution": "creator"}],
        })
        merged = [c for c in index["concepts"] if len(c["courses"]) == 2]
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(index["divergent"]), 1)
        self.assertEqual(len(index["divergent"][0]["claim_refs"]), 3)

    def test_second_brain_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "catalog").mkdir()
            (root / "catalog" / "sources.json").write_text(
                json.dumps({"sources": [{"id": "V1"}], "memberships": [{"source_key": "youtube:V1"}]}),
                encoding="utf-8")
            (root / "catalog" / "courses.json").write_text(
                json.dumps({"courses": [{"id": "c1", "title": "C1"}]}), encoding="utf-8")
            (root / "courses" / "c1" / "lessons").mkdir(parents=True)
            (root / "courses" / "c1" / "lessons" / "01-a.md").write_text("# A\n", encoding="utf-8")
            (root / "knowledge").mkdir()
            (root / "knowledge" / "evidence.json").write_text("[]", encoding="utf-8")
            (root / "knowledge" / "claims.json").write_text("[]", encoding="utf-8")
            summary = generate_second_brain_indexes(root)
            self.assertEqual(summary["courses"][0]["lessons"], ["01-a.md"])
            self.assertTrue((root / "generated" / "second-brain-index.md").is_file())


class CodeEvidenceTests(unittest.TestCase):
    def test_extract_code_lines_filters_prose(self) -> None:
        text = ("Welcome back to the course everyone\n"
                "def create_order(user_id):\n"
                "    return Order.query.all()\n"
                "Let us look at the next example now\n")
        lines = extract_code_lines(text)
        self.assertIn("def create_order(user_id):", lines)
        self.assertIn("return Order.query.all()", lines)
        self.assertFalse(any("Welcome" in line for line in lines))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("tesseract"), "ffmpeg+tesseract required")
    def test_code_records_from_synthetic_frame(self) -> None:
        from media_distill.ocr import code_evidence_records

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            tf = td / "line.txt"
            tf.write_text("def create_order(user_id):", encoding="utf-8")
            image = td / "frame.png"
            proc = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=800x200:d=1",
                 "-vf", f"drawtext=textfile={tf}:fontcolor=white:fontsize=28:x=16:y=16",
                 "-frames:v", "1", str(image)], capture_output=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode()[-300:])
            records = code_evidence_records(image, creator_id="c", course_id="k", video_id="V1", at_ms=5000)
            self.assertTrue(records)
            for record in records:
                self.assertEqual(record["kind"], "repository_code")
                self.assertEqual(validate_evidence(record), [])


class CliHierarchyTests(unittest.TestCase):
    def test_status_and_discover_and_verify_alias(self) -> None:
        self.assertIn(cli_main(["status"]), (0, 1))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(cli_main(["discover", str(root)]), 0)
            manifest = {"source_url": "https://www.youtube.com/playlist?list=PLx",
                        "videos": [{"id": "V1", "title": "T", "url": "https://www.youtube.com/watch?v=V1"}]}
            mpath = root / "playlist.json"
            mpath.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(cli_main(["verify", str(mpath)]), 0)

    def test_plan_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            (proj / "input").mkdir(parents=True)
            (proj / "manifests").mkdir(parents=True)
            (proj / "input" / "V1.it.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n", encoding="utf-8")
            (proj / "manifests" / "playlist.json").write_text(json.dumps({
                "source_url": "https://www.youtube.com/playlist?list=PLx",
                "videos": [{"id": "V1", "title": "T", "url": "https://www.youtube.com/watch?v=V1"}]}), encoding="utf-8")
            self.assertEqual(cli_main(["plan", str(proj)]), 0)
            self.assertFalse((proj / "transcripts").exists())


if __name__ == "__main__":
    unittest.main()
