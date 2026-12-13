"""Regression tests for GGA round-29 credential-boundary findings."""

import tempfile
import unittest

from media_distill.citations import build_citation
from media_distill.timed_transcript import parse_timed_transcript
from media_distill.wf04_manifest import emit_wf04_manifest
from media_distill.windows import CheckpointStore, _sanitize_output


class CredentialBoundaryTests(unittest.TestCase):
    def test_storage_roles_credential_key_rejected(self):
        with self.assertRaises(ValueError):
            emit_wf04_manifest(
                {"videos": [{"url": "https://www.youtube.com/watch?v=abc123XYZ_-",
                             "artifact_path": "clip.mp4"}]},
                b"media-bytes",
                boundary_class="personal",
                provenance_ref="evidence-2026-01",
                acquisition_system="youtube-dl",
                received_at="2026-01-01T00:00:00Z",
                storage_roles={"client_secret": "hunter2"},
            )

    def test_natural_key_auth_token_rejected(self):
        with self.assertRaises(ValueError):
            build_citation(
                {"start_ms": 0, "end_ms": 1000, "text": "hello"},
                transcript_timed_hash_hex="a" * 64,
                processing_fingerprint="b" * 64,
                natural_key="personal|youtube|auth_token=abc",
            )

    def test_speaker_credential_not_emitted(self):
        vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n<v auth_token=abc>hello</v>\n"
        result = parse_timed_transcript(vtt, None)
        speakers = [record.get("speaker") for record in result.records]
        self.assertNotIn("auth_token=abc", speakers)
        self.assertNotIn("abc", [s for s in speakers if s])

    def test_mark_done_output_ref_credential_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(tmp)
            record = store.mark_done(0, "a" * 64, "auth_token=topsecret")
            self.assertNotIn("topsecret", record["output_ref"])

    def test_sanitize_session_id_key_redacted(self):
        cleaned = _sanitize_output({"sessionId": "topsecret"})
        self.assertEqual(cleaned, {"sessionId": "redacted"})


if __name__ == "__main__":
    unittest.main()
