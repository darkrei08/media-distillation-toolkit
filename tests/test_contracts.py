import unittest

from media_distill.contracts import (
    SCHEMA_VERSION,
    source_entry,
    source_key,
    validate_course,
    validate_creator,
    validate_evidence,
    validate_membership,
    validate_source_entry,
)


def _entry(**overrides):
    entry = source_entry(
        "youtube", "VIDONE12345", "Foundations", "https://www.youtube.com/watch?v=VIDONE12345",
        source_url="https://www.youtube.com/playlist?list=PLtest",
    )
    entry.update(overrides)
    return entry


class SourceEntryTests(unittest.TestCase):
    def test_valid_entry_passes(self) -> None:
        self.assertEqual(validate_source_entry(_entry()), [])
        self.assertEqual(source_key("youtube", "VIDONE12345"), "youtube:VIDONE12345")

    def test_missing_platform_id_fails(self) -> None:
        entry = _entry()
        del entry["platform_id"]
        self.assertIn("missing_or_empty:platform_id", validate_source_entry(entry))

    def test_unknown_state_and_origin_fail(self) -> None:
        self.assertIn("unknown_state", validate_source_entry(_entry(state="bogus")))
        self.assertIn(
            "unknown_transcript_origin",
            validate_source_entry(_entry(transcript_origin="magic")),
        )

    def test_origin_without_transcript_fails(self) -> None:
        self.assertIn(
            "origin_without_transcript",
            validate_source_entry(_entry(transcript_origin="asr")),
        )
        ok = _entry(state="transcribed", transcript_origin="asr")
        self.assertEqual(validate_source_entry(ok), [])

    def test_bad_hash_fails(self) -> None:
        entry = _entry(state="transcribed", transcript_origin="downloaded", transcript_hash="zz")
        self.assertIn("invalid_transcript_hash", validate_source_entry(entry))


class MembershipCreatorCourseTests(unittest.TestCase):
    def test_membership_validation(self) -> None:
        good = {"course_id": "laravel-13-vue-3", "source_key": "youtube:VIDONE12345", "position": 3}
        self.assertEqual(validate_membership(good), [])
        self.assertIn("invalid_course_id", validate_membership({**good, "course_id": "Bad Slug"}))
        self.assertIn("invalid_position", validate_membership({**good, "position": 0}))

    def test_creator_and_course_validation(self) -> None:
        self.assertEqual(
            validate_creator({"id": "miciodev", "name": "MicioDev", "schema_version": SCHEMA_VERSION}),
            [],
        )
        self.assertEqual(
            validate_course({"id": "laravel-13-vue-3", "creator_id": "miciodev"}), []
        )
        self.assertIn(
            "unsupported_schema_version",
            validate_course({"id": "x", "creator_id": "miciodev", "schema_version": 99}),
        )

    def test_evidence_validation(self) -> None:
        self.assertEqual(
            validate_evidence({"source_key": "youtube:VIDONE12345", "kind": "asr", "artifact_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}), []
        )
        self.assertIn(
            "unknown_evidence_kind",
            validate_evidence({"source_key": "youtube:VIDONE12345", "kind": "vibes"}),
        )




class ClaimValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        from media_distill.contracts import validate_claim

        self.validate_claim = validate_claim
        self.index = {
            "ev-spoken": {"kind": "spoken", "source_key": "youtube:VIDONE12345", "schema_version": 1, "artifact_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
            "ev-inference": {"kind": "inference", "source_key": "youtube:VIDONE12345", "schema_version": 1, "artifact_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
            "ev-docs": {"kind": "official_docs", "source_key": "youtube:VIDONE12345", "schema_version": 1, "artifact_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        }

    def test_creator_claim_with_source_passes(self) -> None:
        claim = {"text": "x", "evidence_ids": ["ev-spoken"], "attribution": "creator"}
        self.assertEqual(self.validate_claim(claim, self.index), [])

    def test_creator_claim_on_inference_only_fails(self) -> None:
        claim = {"text": "x", "evidence_ids": ["ev-inference"], "attribution": "creator"}
        self.assertIn("creator_attribution_without_source", self.validate_claim(claim, self.index))

    def test_inference_claim_requires_flag(self) -> None:
        claim = {"text": "x", "evidence_ids": ["ev-inference"], "attribution": "inference"}
        self.assertIn("inference_flag_required", self.validate_claim(claim, self.index))
        claim["inference"] = True
        self.assertEqual(self.validate_claim(claim, self.index), [])

    def test_unknown_evidence_fails(self) -> None:
        claim = {"text": "x", "evidence_ids": ["nope"], "attribution": "creator"}
        self.assertIn("unknown_evidence:nope", self.validate_claim(claim, self.index))

    def test_missing_evidence_fails(self) -> None:
        claim = {"text": "x", "attribution": "creator"}
        self.assertIn("missing_evidence_ids", self.validate_claim(claim, self.index))




    def test_creator_claim_on_docs_only_fails(self) -> None:
        claim = {"text": "x", "evidence_ids": ["ev-docs"], "attribution": "creator"}
        self.assertIn("creator_attribution_without_source", self.validate_claim(claim, self.index))

    def test_documentation_claim_on_spoken_only_fails(self) -> None:
        claim = {"text": "x", "evidence_ids": ["ev-spoken"], "attribution": "documentation"}
        self.assertIn("documentation_without_documentation_source", self.validate_claim(claim, self.index))

    def test_structurally_invalid_evidence_fails_claim(self) -> None:
        self.index["bad"] = {"kind": "spoken"}
        claim = {"text": "x", "evidence_ids": ["bad"], "attribution": "creator"}
        self.assertIn("invalid_evidence:bad", self.validate_claim(claim, self.index))


if __name__ == "__main__":
    unittest.main()
