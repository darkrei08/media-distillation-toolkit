"""WF-10 publication-contract tests (gate, timed CJ-1, citations, windows, WF-04)."""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from media_distill.citations import build_citation, human_form, resolve_citation, segment_id
from media_distill.cli import main
from media_distill.rights_gate import check_enqueue, validate_gate
from media_distill.timed_transcript import (
    dedupe_rolling,
    parse_timed_transcript,
    transcript_timed_hash,
)
from media_distill.wf04_manifest import canonical_url, emit_wf04_manifest
from media_distill.windows import (
    CheckpointStore,
    Transcriber,
    build_frame_ocr_blocks,
    expected_units,
    run_windows,
    unit_index_for_ms,
)

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)
HASH64 = "a" * 64

# Golden-vector fixture (test_golden_vector_*). Texts are already NT-1
# canonical, so text bytes enter the framed payloads verbatim.
GOLDEN_RECORDS = [
    {"start_ms": 1000, "end_ms": 2000, "speaker": "Alice", "text": "ciao mondo"},
    {"start_ms": 59000, "end_ms": 61000, "speaker": None, "text": "attraversa il confine"},
]
GOLDEN_TIMED_HASH = "65ccb6b434656da7b5789f6885ebc75969fec8f52a34e7fc7279b24886a50de7"
GOLDEN_SEGMENT_ID = "370c135a46ec07918f2c624ba352fd08f276addd64d333db5a612570755eec86"


def valid_gate(**overrides):
    record = {
        "source_url": "https://www.youtube.com/watch?v=abc123XYZ_-",
        "rights_basis": "own_or_controlled",
        "rights_evidence_ref": "urn:evidence:gate-1",
        "platform_terms_status": "compatible",
        "consent_recorded_at": "2026-12-01T00:00:00Z",
        "actor_role": "operator",
        "intended_use": "private",
        "licence_id": None,
        "expires_at": None,
        "own_or_controlled_exception": False,
    }
    record.update(overrides)
    return record


class EnqueueGateTests(unittest.TestCase):
    def _gate_path(self, root: Path, **overrides) -> Path:
        path = root / "gate.json"
        path.write_text(json.dumps(valid_gate(**overrides)), encoding="utf-8")
        return path

    def test_publication_gate_denied_for_enqueue(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gate = self._gate_path(root, intended_use="publication")
            with mock.patch("media_distill.cli.PinchflatClient") as client:
                rc = main(["enqueue", "https://www.youtube.com/watch?v=abc123XYZ_-", "--gate", str(gate)])
            self.assertEqual(rc, 1)
            client.return_value.submit.assert_not_called()

    def test_private_gate_enqueues(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gate = self._gate_path(root)
            with mock.patch("media_distill.cli.PinchflatClient") as client:
                client.return_value.submit.return_value = 1
                rc = main(["enqueue", "https://www.youtube.com/watch?v=abc123XYZ_-", "--gate", str(gate)])
            self.assertEqual(rc, 0)
            client.return_value.submit.assert_called_once()


class RightsGateTests(unittest.TestCase):
    def test_valid_gate(self):
        ok, reasons, normalized = validate_gate(valid_gate(), NOW)
        self.assertTrue(ok, reasons)
        self.assertEqual(reasons, [])
        self.assertIn("own_or_controlled_exception", normalized)

    def test_deny_matrix(self):
        cases = [
            ({"rights_basis": None}, "missing_rights_basis"),
            ({"rights_basis": "public_url"}, "invalid_rights_basis"),
            ({"platform_terms_status": "incompatible"}, "platform_terms_incompatible"),
            ({"platform_terms_status": None}, "missing_platform_terms_status"),
            ({"rights_basis": "creative_commons", "licence_id": None},
             "licence_id_required_for_creative_commons"),
            ({"intended_use": "commercial"}, "invalid_intended_use"),
        ]
        for overrides, code in cases:
            with self.subTest(code=code):
                ok, reasons, _ = validate_gate(valid_gate(**overrides), NOW)
                self.assertFalse(ok)
                self.assertIn(code, reasons)

    def test_unhashable_non_string_enum_fields_denied_not_exception(self):
        cases = (
            {"rights_basis": []},
            {"rights_basis": {}},
            {"rights_basis": 123},
            {"platform_terms_status": {}},
            {"platform_terms_status": []},
            {"intended_use": 123},
            {"intended_use": []},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                ok, reasons, _ = validate_gate(valid_gate(**overrides), NOW)
                self.assertFalse(ok)
                self.assertIn("invalid_field_type", reasons)
                ok2, reasons2 = check_enqueue(valid_gate(**overrides), NOW)
                self.assertFalse(ok2)
                self.assertIn("invalid_field_type", reasons2)

    def test_cc_with_licence_passes(self):
        ok, reasons, _ = validate_gate(
            valid_gate(rights_basis="creative_commons", licence_id="CC-BY-4.0"), NOW)
        self.assertTrue(ok, reasons)

    def test_unknown_terms_denied_without_exception(self):
        for overrides in (
            {"platform_terms_status": "unknown"},
            {"platform_terms_status": "unknown", "own_or_controlled_exception": True,
             "rights_basis": "uploader_written_consent"},
        ):
            ok, reasons, _ = validate_gate(valid_gate(**overrides), NOW)
            self.assertFalse(ok)
            self.assertIn("platform_terms_unknown", reasons)

    def test_unknown_terms_exception_own_or_controlled(self):
        ok, reasons, _ = validate_gate(
            valid_gate(platform_terms_status="unknown", own_or_controlled_exception=True), NOW)
        self.assertTrue(ok, reasons)

    def test_expiry_on_or_after_now_denies(self):
        for expires in ("2026-12-11T00:00:00Z", "2026-01-01T00:00:00Z"):
            ok, reasons, _ = validate_gate(valid_gate(expires_at=expires), NOW)
            self.assertFalse(ok)
            self.assertIn("rights_expired", reasons)
        ok, _, _ = validate_gate(valid_gate(expires_at="2026-12-11T00:00:01Z"), NOW)
        self.assertTrue(ok)
        ok, reasons, _ = validate_gate(valid_gate(expires_at="not-a-date"), NOW)
        self.assertFalse(ok)
        self.assertIn("invalid_expires_at", reasons)

    def test_missing_record_denied_by_default(self):
        ok, reasons, _ = validate_gate(None, NOW)
        self.assertFalse(ok)
        self.assertIn("gate_record_missing_or_invalid", reasons)
        self.assertEqual(check_enqueue(None, NOW), (False, ["gate_missing"]))
        self.assertEqual(check_enqueue(valid_gate(), NOW), (True, []))
        ok, _ = check_enqueue(valid_gate(platform_terms_status="incompatible"), NOW)
        self.assertFalse(ok)

    def test_strict_rfc3339_timestamps(self):
        # Space separator and naive datetimes are not RFC 3339: deny.
        for bad in ("2026-12-01 00:00:00+00:00", "2026-12-01T00:00:00"):
            ok, reasons, _ = validate_gate(valid_gate(consent_recorded_at=bad), NOW)
            self.assertFalse(ok)
            self.assertIn("invalid_consent_recorded_at", reasons)
            ok, reasons, _ = validate_gate(valid_gate(expires_at=bad), NOW)
            self.assertFalse(ok)
            self.assertIn("invalid_expires_at", reasons)
        for good in ("2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00Z",
                     "2026-12-01T00:00:00.123+02:00"):
            ok, reasons, _ = validate_gate(valid_gate(consent_recorded_at=good), NOW)
            self.assertTrue(ok, reasons)
        ok, reasons, _ = validate_gate(
            valid_gate(expires_at="2027-01-01T00:00:00+00:00"), NOW)
        self.assertTrue(ok, reasons)
        ok, reasons, _ = validate_gate(
            valid_gate(expires_at="2027-01-01T00:00:00Z"), NOW)
        self.assertTrue(ok, reasons)

    def test_gate_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate.json"
            path.write_text(json.dumps(valid_gate()), encoding="utf-8")
            self.assertEqual(main(["gate", str(path), "--now", "2026-12-11T00:00:00Z"]), 0)
            path.write_text(json.dumps(valid_gate(expires_at="2020-01-01T00:00:00Z")), encoding="utf-8")
            self.assertEqual(main(["gate", str(path), "--now", "2026-12-11T00:00:00Z"]), 1)


VTT = """WEBVTT - test

00:00:01.500 --> 00:00:04.250 align:start
<v Alice>hello <b>world</b></v>

00:05.500 --> 00:07.000
plain line

00:00:03.000 --> 00:00:05.000
out of order cue
"""

SRT = """1
00:00:01,500 --> 00:00:04,250
NAME: not a speaker
<i>styled</i> text

2
00:00:05,000 --> 00:00:06,000
second
"""

ASS = """[Script Info]
Title: t

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.50,0:00:04.25,Default,Alice,0,0,0,,{\\pos(10,10)}hello \\N world
"""


class TimedTranscriptTests(unittest.TestCase):
    def test_vtt_ms_precision_end_and_speaker(self):
        result = parse_timed_transcript(VTT)
        self.assertEqual(len(result.records), 2)
        first = result.records[0]
        self.assertEqual(first["start_ms"], 1500)
        self.assertEqual(first["end_ms"], 4250)
        self.assertEqual(first["speaker"], "Alice")
        self.assertEqual(first["text"], "hello world")
        self.assertEqual(result.records[1]["start_ms"], 5500)  # MM:SS.mmm
        self.assertEqual(result.records[1]["end_ms"], 7000)

    def test_out_of_order_quarantined_not_sorted(self):
        result = parse_timed_transcript(VTT)
        self.assertEqual(len(result.quarantine), 1)
        self.assertEqual(result.quarantine[0]["reason"], "out_of_order_cue")
        self.assertEqual(result.quarantine[0]["record"]["start_ms"], 3000)

    def test_srt_speaker_null_and_tags_stripped(self):
        result = parse_timed_transcript(SRT)
        self.assertIsNone(result.records[0]["speaker"])
        self.assertEqual(result.records[0]["text"], "NAME: not a speaker\nstyled text")
        self.assertEqual(result.records[0]["end_ms"], 4250)
        self.assertEqual(result.records[1]["text"], "second")

    def test_ass_centiseconds_times_ten_and_override_stripped(self):
        result = parse_timed_transcript(ASS)
        self.assertEqual(result.records[0]["start_ms"], 1500)
        self.assertEqual(result.records[0]["end_ms"], 4250)
        self.assertEqual(result.records[0]["text"], "hello\nworld")  # \\N is a line break
        self.assertIsNone(result.records[0]["speaker"])

    def test_hash_is_framed_cj1_and_order_sensitive_to_text(self):
        records = parse_timed_transcript(VTT).records
        digest = transcript_timed_hash(records)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        changed = [dict(r) for r in records]
        changed[0]["text"] = "hello mars"
        self.assertNotEqual(digest, transcript_timed_hash(changed))
        timed_only = [dict(r, start_ms=r["start_ms"] + 1) for r in records]
        self.assertNotEqual(digest, transcript_timed_hash(timed_only))

    def test_golden_vector_timed_hash_and_segment_id(self):
        # Independent spec recomputation, no library CJ-1/NT-1 helpers:
        # sorted-key CJ-1 lines (end_ms, speaker, start_ms, text), LF-joined,
        # no trailing LF, framed as label || 0x00 || payload.
        lines = [
            '{"end_ms":2000,"speaker":"Alice","start_ms":1000,"text":"ciao mondo"}',
            '{"end_ms":61000,"speaker":null,"start_ms":59000,"text":"attraversa il confine"}',
        ]
        payload = "\n".join(lines).encode("utf-8")
        expected_hash = hashlib.sha256(b"transcript_timed:v1\x00" + payload).hexdigest()
        self.assertEqual(expected_hash, GOLDEN_TIMED_HASH)
        self.assertEqual(transcript_timed_hash(GOLDEN_RECORDS), GOLDEN_TIMED_HASH)
        # segment_media:v1 || 0x00 || raw32(hash) || 0x00 || start_ms || 0x00
        # || end_ms || 0x00 || nt1 text bytes (record 0).
        seg_payload = (
            b"segment_media:v1\x00" + bytes.fromhex(expected_hash) + b"\x00"
            + b"1000" + b"\x00" + b"2000" + b"\x00" + "ciao mondo".encode("utf-8")
        )
        expected_segment = hashlib.sha256(seg_payload).hexdigest()
        self.assertEqual(expected_segment, GOLDEN_SEGMENT_ID)
        self.assertEqual(segment_id(GOLDEN_RECORDS[0], expected_hash), GOLDEN_SEGMENT_ID)

    def test_rolling_dedup_is_separate_stage(self):
        records = [
            {"start_ms": 0, "end_ms": 1000, "speaker": None, "text": "hello"},
            {"start_ms": 1000, "end_ms": 2000, "speaker": None, "text": "hello"},
            {"start_ms": 2000, "end_ms": 3000, "speaker": None, "text": "hello brave new world"},
        ]
        self.assertEqual(len(dedupe_rolling(records, enabled=False)), 3)
        deduped = dedupe_rolling(records, enabled=True)
        self.assertEqual([r["text"] for r in deduped], ["hello", "brave new world"])

    def test_timed_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.vtt"
            out = Path(tmp) / "out.json"
            src.write_text(VTT, encoding="utf-8")
            self.assertEqual(main(["timed", str(src), "--output", str(out)]), 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["records"][0]["start_ms"], 1500)
            self.assertEqual(len(payload["quarantine"]), 1)


def sample_records():
    return [
        {"start_ms": 1000, "end_ms": 2000, "speaker": "Alice", "text": "ciao mondo"},
        {"start_ms": 59000, "end_ms": 61000, "speaker": None, "text": "attraversa il confine"},
        {"start_ms": 1234500, "end_ms": 1235800, "speaker": None, "text": "ultimo"},
    ]


class CitationTests(unittest.TestCase):
    def setUp(self):
        self.records = sample_records()
        self.timed_hash = transcript_timed_hash(self.records)

    def build(self, record, **kw):
        kw.setdefault("transcript_timed_hash_hex", self.timed_hash)
        kw.setdefault("processing_fingerprint", "b" * 64)
        kw.setdefault("natural_key", "personal|media-drop|clip-0001")
        return build_citation(record, **kw)

    def test_roundtrip(self):
        for record in self.records:
            citation = self.build(record)
            resolved = resolve_citation(citation, {self.timed_hash: self.records})
            self.assertEqual(resolved, record)
        other = self.build(self.records[0])
        wrong = resolve_citation(other, {self.timed_hash: sample_records()[1:]})
        self.assertIsNone(wrong)

    def test_cross_window_and_index(self):
        inside = self.build(self.records[0])
        self.assertEqual((inside["window_index"], inside["cross_window"]), (0, False))
        crossing = self.build(self.records[1])
        self.assertEqual((crossing["window_index"], crossing["cross_window"]), (0, True))
        late = self.build(self.records[2])
        self.assertEqual(late["window_index"], 20)
        self.assertFalse(late["cross_window"])

    def test_segment_identity_depends_on_words_not_only_times(self):
        record = dict(self.records[0])
        changed = dict(record, text="altre parole")
        self.assertNotEqual(self.build(record)["segment_id"], self.build(changed)["segment_id"])

    def test_natural_key_accepts_canonical_url_rejects_paths(self):
        url_key = "personal|media-drop|https://example.com/clip.mp4"
        citation = self.build(self.records[0], natural_key=url_key)
        self.assertEqual(citation["natural_key"], url_key)
        for bad in ("/personal|media-drop|clip-0001",
                    "/home/alice/x|y",
                    "personal|media-drop|../x",
                    "personal|media-drop|a\\b",
                    "personal|drop|file:///home/alice/clip.mp4",
                    "personal|drop|ftp://example.com/clip.mp4",
                    "no-pipe-at-all"):
            with self.subTest(natural_key=bad):
                with self.assertRaises(ValueError) as ctx:
                    self.build(self.records[0], natural_key=bad)
                self.assertIn("natural_key", str(ctx.exception))

    def test_human_form_and_percent_encoding(self):
        citation = self.build(self.records[2])
        self.assertEqual(human_form(citation), "media:clip-0001@00:20:34.500-00:20:35.800")
        weird = self.build(self.records[0], natural_key="personal|media-drop|a@b:c")
        self.assertTrue(human_form(weird).startswith("media:a%40b%3Ac@"))


class WindowsTests(unittest.TestCase):
    def test_expected_units_and_index(self):
        self.assertEqual(expected_units(0), 0)
        self.assertEqual(expected_units(1), 1)
        self.assertEqual(expected_units(60000), 1)
        self.assertEqual(expected_units(60001), 2)
        self.assertEqual(expected_units(300000), 5)
        self.assertEqual(unit_index_for_ms(59999), 0)
        self.assertEqual(unit_index_for_ms(60000), 1)
        self.assertEqual(unit_index_for_ms(1234500), 20)

    def test_checkpoint_resume_after_crash_at_unit_2(self):
        calls = []

        def flaky(unit):
            calls.append(unit)
            if unit == 2 and calls.count(2) == 1:
                raise RuntimeError("crash at unit 2")
            return f"out-{unit}"

        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            with self.assertRaises(RuntimeError):
                run_windows([0, 1, 2, 3, 4], flaky, store)
            self.assertEqual(calls, [0, 1, 2])
            outputs = run_windows([0, 1, 2, 3, 4], flaky, store, resume=True)
            self.assertEqual(calls, [0, 1, 2, 2, 3, 4])  # only remaining processed
            with tempfile.TemporaryDirectory() as tmp2:
                clean = run_windows([0, 1, 2, 3, 4], lambda u: f"out-{u}",
                                    CheckpointStore(Path(tmp2) / "ck"))
            self.assertEqual(outputs, clean)
            saved = store.load(0)
            self.assertEqual(saved["status"], "done")
            self.assertEqual(saved["output_ref"], "out-0")

    def test_mark_done_sanitizes_output_ref_to_basename(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            record = store.mark_done(0, hashlib.sha256(b"out-json-0").hexdigest(), "/home/alice/out.json")
            self.assertEqual(record["output_ref"], "out.json")
            self.assertEqual(store.load(0)["output_ref"], "out.json")
            record = store.mark_done(1, hashlib.sha256(b"out-json-1").hexdigest(), r"C:\x\out.json")
            self.assertEqual(record["output_ref"], "out.json")
            self.assertEqual(store.load(1)["output_ref"], "out.json")
            for bad in ("", "/", "/home/alice/", "C:\\\\"):
                with self.subTest(output_ref=bad):
                    with self.assertRaises(ValueError):
                        store.mark_done(2, hashlib.sha256(b"out-json-2").hexdigest(), bad)
            self.assertIsNone(store.load(2))

    def test_mark_done_rejects_non_hex64_unit_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            for bad in ("/home/alice/x", "abc", "A" * 64, "a" * 63, "", None):
                with self.subTest(unit_hash=bad):
                    with self.assertRaises(ValueError) as ctx:
                        store.mark_done(0, unit_hash=bad, output_ref="out.json")
                    self.assertIn("unit_hash", str(ctx.exception))
                    self.assertIsNone(store.load(0))  # nothing written
            valid = hashlib.sha256(b"unit-0-content").hexdigest()
            record = store.mark_done(0, unit_hash=valid, output_ref="out.json")
            self.assertEqual(record["unit_hash"], valid)
            self.assertEqual(store.load(0)["unit_hash"], valid)

    def test_sanitize_preserves_free_text_starting_with_slash(self):
        def process(unit):
            return {
                "text": "/not a path just words",
                "path": "/home/alice/out.bin",
                "nested": {"artifact": "/home/alice/deep.bin",
                           "win": r"C:\Users\Alice\win.bin",
                           "note": "/leading slash text with spaces"},
                "ocr_text": "/" + "a" * 1030,
            }
        expected = [{
            "text": "/not a path just words",
            "path": "out.bin",
            "nested": {"artifact": "deep.bin", "win": "win.bin",
                       "note": "leading slash text with spaces"},
            "ocr_text": "/" + "a" * 1030,
        }]
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            first = run_windows([0], process, store)
            self.assertEqual(first, expected)
            self.assertEqual(store.load(0)["output"], expected[0])
            self.assertEqual(run_windows([0], process, store, resume=True), expected)

    def test_run_windows_sanitizes_output_paths_deterministically(self):
        calls = []

        def process(unit):
            calls.append(unit)
            if unit == 0:
                return {
                    "path": "/home/alice/out.bin",
                    "n": 1,
                    "items": [r"C:\Users\Alice\win.bin", "rel/file.txt",
                              {"deep": "/x/y/z.txt"}],
                    "relative": "some/relative.txt",
                }
            return "/home/alice/out.bin"

        # v3 contract: content keys preserved; every other absolute-path
        # string basename-reduced; relative strings untouched.
        expected = [{
            "path": "out.bin",
            "n": 1,
            "items": ["win.bin", "rel/file.txt", {"deep": "z.txt"}],
            "relative": "some/relative.txt",
        }, "out.bin"]
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            first = run_windows([0, 1], process, store)
            self.assertEqual(first, expected)
            self.assertEqual(store.load(0)["output"], expected[0])
            calls.clear()
            resumed = run_windows([0, 1], process, store, resume=True)
            self.assertEqual(calls, [])  # nothing reprocessed
            self.assertEqual(resumed, first)

    def test_mark_done_sanitizes_output_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            record = store.mark_done(
                0, hashlib.sha256(b"object-output").hexdigest(), "unit-000000",
                output={"path": "/home/alice/out.bin",
                        "nested": [r"C:\x\y.bin", "rel.txt"]})
            expected = {"path": "out.bin", "nested": ["y.bin", "rel.txt"]}
            self.assertEqual(record["output"], expected)
            self.assertEqual(store.load(0)["output"], expected)

    def test_no_resume_reprocesses(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            run_windows([0], lambda u: calls.append(u) or "x", store)
            run_windows([0], lambda u: calls.append(u) or "x", store, resume=False)
        self.assertEqual(calls, [0, 0])

    def test_checkpoint_unit_hash_mismatch_reprocesses_only_changed_unit(self):
        # Caller contract (windows._unit_parts/run_windows): a mapping unit
        # carries a caller-derived unit_hash; resume reprocesses when it
        # differs from the checkpointed hash. Plain int units carry no hash
        # (run_windows synthesizes a sha256 hex64 from the index), so they cannot express a content
        # change; this test therefore uses mapping units as a real caller
        # would. Deviation asserted as actual behaviour: only the mismatched
        # unit is reprocessed; later (tail) units are NOT invalidated.
        def unit_hash_for(content):
            return hashlib.sha256(content.encode("utf-8")).hexdigest()

        def make_units(contents):
            return [{"unit_index": i, "unit_hash": unit_hash_for(c), "content": c}
                    for i, c in enumerate(contents)]

        calls = []

        def process(unit):
            calls.append(unit["unit_index"])
            return f"out:{unit['content']}"

        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            first = run_windows(make_units(["alpha", "beta", "gamma"]), process, store)
            self.assertEqual(calls, [0, 1, 2])
            calls.clear()
            second = run_windows(make_units(["alpha", "beta-changed", "gamma"]),
                                 process, store, resume=True)
            self.assertEqual(calls, [1])  # only mismatched unit reprocessed
            self.assertEqual(second[0], first[0])
            self.assertEqual(second[2], first[2])  # tail not invalidated
            self.assertEqual(second[1], "out:beta-changed")
            self.assertEqual(store.load(1)["unit_hash"], unit_hash_for("beta-changed"))


class Wf04ManifestTests(unittest.TestCase):
    QUEUE = {
        "source_url": "https://www.youtube.com/watch?v=abc123XYZ_-&utm_source=x",
        "videos": [{
            "id": "local-1", "title": "Clip", "url": "https://www.youtube.com/watch?v=abc123XYZ_-",
            "artifact_path": "/host/private/clip.mp4",
            "artifact_completed_at": "2026-12-10T00:00:00Z",
        }],
    }

    def emit(self, media=b"fake-media-bytes", **kw):
        kw.setdefault("boundary_class", "personal")
        kw.setdefault("provenance_ref", "urn:provenance:test-1")
        kw.setdefault("acquisition_system", "media-drop")
        kw.setdefault("received_at", "2026-12-10T00:00:00Z")
        return emit_wf04_manifest(self.QUEUE, media, **kw)

    def test_hash_natural_key_and_shape(self):
        manifest = self.emit()
        self.assertEqual(manifest["content_hash"]["value"],
                         hashlib.sha256(b"fake-media-bytes").hexdigest())
        self.assertEqual(manifest["content_hash"]["basis"], "original_file")
        self.assertEqual(manifest["source"]["external_id"], "abc123XYZ_-")
        self.assertEqual(manifest["idempotency"]["natural_key"],
                         "personal|media-drop|abc123XYZ_-")
        self.assertEqual(manifest["source"]["original_filename"], "clip.mp4")
        self.assertEqual(manifest["source"]["size_bytes"], len(b"fake-media-bytes"))
        self.assertEqual(manifest["failure_state"], {"state": "accepted"})
        self.assertEqual(manifest["received_at"], "2026-12-10T00:00:00Z")

    def test_no_artifact_path_anywhere(self):
        def scan(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    self.assertNotEqual(key, "artifact_path")
                    scan(item)
            elif isinstance(value, list):
                for item in value:
                    scan(item)
        scan(self.emit())

    def test_canonical_url_when_no_platform_id_and_path_input(self):
        queue = {"source_url": "https://Example.COM/media/clip.mp4#frag?utm_medium=x",
                 "videos": [{"id": "1", "title": "t", "url": "https://example.com/media/clip.mp4"}]}
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as handle:
            handle.write(b"x")
            tmp_path = handle.name
        try:
            manifest = emit_wf04_manifest(queue, tmp_path, boundary_class="household",
                                          provenance_ref="urn:p:1", acquisition_system="media-drop",
                                          received_at="2026-12-10T00:00:00Z")
        finally:
            Path(tmp_path).unlink()
        self.assertEqual(manifest["source"]["external_id"], "https://example.com/media/clip.mp4")
        self.assertEqual(manifest["idempotency"]["natural_key"],
                         "household|media-drop|https://example.com/media/clip.mp4")

    def test_validation_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            self.emit(boundary_class="tenant-secret")
        with self.assertRaises(ValueError) as ctx:
            self.emit(failure_state="quarantined")
        self.assertIn("failure_state.reason_code", str(ctx.exception))
        with self.assertRaises(ValueError):
            emit_wf04_manifest(self.QUEUE, b"x", boundary_class="personal",
                               provenance_ref="urn:p:1", acquisition_system="bad|system",
                               received_at="2026-12-10T00:00:00Z")

    def test_url_credentials_and_query_stripped_from_external_id(self):
        credentialed = "https://user:pass@Example.COM/media/clip.mp4?token=secret#frag"
        queue = {"source_url": credentialed,
                 "videos": [{"id": "1", "title": "t", "url": credentialed}]}
        manifest = emit_wf04_manifest(queue, b"x", boundary_class="personal",
                                      provenance_ref="urn:p:1", acquisition_system="media-drop",
                                      received_at="2026-12-10T00:00:00Z")
        external_id = manifest["source"]["external_id"]
        natural_key = manifest["idempotency"]["natural_key"]
        self.assertEqual(external_id, "https://example.com/media/clip.mp4")
        for value in (external_id, natural_key):
            self.assertNotIn("pass", value)
            self.assertNotIn("secret", value)
            self.assertNotIn("token", value)

    def test_canonical_url_rejects_non_http_schemes(self):
        for url in ("file:///home/alice/clip.mp4", "ftp://example.com/clip.mp4"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as ctx:
                    canonical_url(url)
                self.assertIn("source.external_id", str(ctx.exception))
        self.assertEqual(canonical_url("https://Example.COM/media/clip.mp4?token=x"),
                         "https://example.com/media/clip.mp4")
        for url in ("https:///home/alice/clip.mp4", "http:///path",
                    "https://user@/home/alice/clip.mp4",
                    "https://user:pass@/home/alice/clip.mp4"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as ctx:
                    canonical_url(url)
                self.assertIn("source.external_id", str(ctx.exception))
        queue = {"source_url": "file:///home/alice/clip.mp4",
                 "videos": [{"id": "1", "url": "file:///home/alice/clip.mp4"}]}
        with self.assertRaises(ValueError) as ctx:
            emit_wf04_manifest(queue, b"x", boundary_class="personal",
                               provenance_ref="urn:p:1", acquisition_system="media-drop",
                               received_at="2026-12-10T00:00:00Z")
        self.assertIn("source.external_id", str(ctx.exception))

    def test_provenance_ref_shape(self):
        for ref in ("/home/alice/private", "../x", "a/../x", "https://example.com/p", "a\\b"):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError) as ctx:
                    self.emit(provenance_ref=ref)
                self.assertIn("provenance_ref", str(ctx.exception))
        manifest = self.emit(provenance_ref="urn:example:prov:1")
        self.assertEqual(manifest["provenance_ref"], "urn:example:prov:1")

    def test_original_filename_basename_stripped(self):
        queue = {"source_url": "https://example.com/media/clip.mp4",
                 "videos": [{"id": "1", "url": "https://example.com/media/clip.mp4",
                             "artifact_path": "/host/private/  .clip.mp4.  "}]}
        manifest = emit_wf04_manifest(queue, b"x", boundary_class="personal",
                                      provenance_ref="urn:p:1", acquisition_system="media-drop",
                                      received_at="2026-12-10T00:00:00Z")
        self.assertEqual(manifest["source"]["original_filename"], "clip.mp4")

    def test_windows_artifact_path_basename(self):
        queue = {"source_url": "https://example.com/media/clip.mp4",
                 "videos": [{"id": "1", "url": "https://example.com/media/clip.mp4",
                             "artifact_path": r"C:\Users\Alice\clip.mp4"}]}
        manifest = emit_wf04_manifest(queue, b"x", boundary_class="personal",
                                      provenance_ref="urn:p:1", acquisition_system="media-drop",
                                      received_at="2026-12-10T00:00:00Z")
        self.assertEqual(manifest["source"]["original_filename"], "clip.mp4")
        self.assertNotIn("Alice", manifest["source"]["original_filename"])
        self.assertNotIn("\\\\", manifest["source"]["original_filename"])

    def test_component_and_reason_code_guards(self):
        for system in ("/home/alice/sys", "a://b", r"a\b", "a/../b", "has space",
                       "tab\tchar"):
            with self.subTest(acquisition_system=system):
                with self.assertRaises(ValueError) as ctx:
                    self.emit(acquisition_system=system)
                self.assertIn("source.system", str(ctx.exception))
        for code in ("../x", "Has Space", "HasSpace", "1abc", "a-b", "a.b"):
            with self.subTest(failure_reason_code=code):
                with self.assertRaises(ValueError) as ctx:
                    self.emit(failure_state="quarantined", failure_reason_code=code)
                self.assertIn("failure_state.reason_code", str(ctx.exception))
        # Valid emit unchanged, and a well-shaped reason code passes.
        manifest = self.emit()
        self.assertEqual(manifest["source"]["system"], "media-drop")
        self.assertEqual(manifest["idempotency"]["natural_key"],
                         "personal|media-drop|abc123XYZ_-")
        ok = self.emit(failure_state="quarantined", failure_reason_code="rights_denied")
        self.assertEqual(ok["failure_state"],
                         {"state": "quarantined", "reason_code": "rights_denied"})

    def test_emit_requires_received_at(self):
        with self.assertRaises(ValueError) as ctx:
            emit_wf04_manifest(self.QUEUE, b"x", boundary_class="personal",
                               provenance_ref="urn:p:1", acquisition_system="media-drop")
        self.assertIn("received_at", str(ctx.exception))


class FrameOcrTests(unittest.TestCase):
    def test_block_shape_and_provenance_local(self):
        frames = [{"frame_hash": "c" * 64, "t_ms": 1500, "bbox": [0, 0, 100, 20]}]
        blocks = build_frame_ocr_blocks(frames, lambda f: ("testo slide", 0.91))
        block = blocks[0].to_dict()
        self.assertEqual(block["frame_hash"], "c" * 64)
        self.assertEqual(block["t_ms"], 1500)
        self.assertTrue(block["provenance_local"])
        self.assertNotIn("content", block)

    def test_bad_frame_hash_rejected(self):
        with self.assertRaises(ValueError):
            build_frame_ocr_blocks([{"frame_hash": "nope", "t_ms": 0, "bbox": None}], lambda f: "x")


class StubTranscriber:
    """Stub ASR: deterministic CJ-1 records per window (no engine)."""

    def transcribe_window(self, unit):
        index = unit["unit_index"]
        return [{"start_ms": index * 60000 + 500, "end_ms": index * 60000 + 2000,
                 "speaker": None, "text": f"parole finestra {index}"}]


class AsrStubEndToEndTests(unittest.TestCase):
    def test_windows_to_citations_with_stub(self):
        self.assertIsInstance(StubTranscriber(), Transcriber)
        transcriber = StubTranscriber()
        units = [{"unit_index": i, "unit_hash": f"{i:064x}"} for i in range(3)]
        with tempfile.TemporaryDirectory() as tmp:
            store = CheckpointStore(Path(tmp) / "ck")
            outputs = run_windows(units, lambda u: transcriber.transcribe_window(u), store)
            again = run_windows(units, lambda u: transcriber.transcribe_window(u), store)
        self.assertEqual(outputs, again)
        records = [r for window in outputs for r in window]
        timed_hash = transcript_timed_hash(records)
        citation = build_citation(records[1], transcript_timed_hash_hex=timed_hash,
                                  processing_fingerprint="d" * 64,
                                  natural_key="personal|media-drop|clip-0001")
        self.assertEqual(resolve_citation(citation, {timed_hash: records}), records[1])
        self.assertEqual(citation["window_index"], 1)


if __name__ == "__main__":
    unittest.main()
