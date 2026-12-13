import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from media_distill.asr import ASRError, transcribe_audio, validate_transcript

ROOT = Path(__file__).parents[1]

VALID_ADAPTER = """
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--input', required=True)
parser.add_argument('--output', required=True)
args = parser.parse_args()
assert Path(args.input).is_file()
Path(args.output).write_text(json.dumps({'language': 'it', 'segments': [{'start': 1.25, 'start_ms': 1250, 'end': 2.5, 'end_ms': 2500, 'text': ' Ciao  mondo '}]}) + '\\n', encoding='utf-8')
"""

MALFORMED_ADAPTER = """
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--input', required=True)
parser.add_argument('--output', required=True)
args = parser.parse_args()
Path(args.output).write_text('{not-json', encoding='utf-8')
"""

FAILED_ADAPTER = """
import argparse

parser = argparse.ArgumentParser()
parser.add_argument('--input', required=True)
parser.add_argument('--output', required=True)
parser.parse_args()
raise SystemExit(7)
"""


class ASRTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.audio = self.root / "audio.wav"
        self.audio.write_bytes(b"audio fixture")
        self.output = self.root / "transcript.json"
        self.addCleanup(self.directory.cleanup)

    def command(self, source: str) -> list[str]:
        return [sys.executable, "-c", source]

    def test_external_adapter_output_is_validated_and_replaced_atomically(self) -> None:
        self.output.write_text('{"old": true}\n', encoding="utf-8")

        result = transcribe_audio(self.audio, self.output, self.command(VALID_ADAPTER))

        self.assertEqual(result, {"language": "it", "segments": [{"start": 1.25, "start_ms": 1250, "end": 2.5, "end_ms": 2500, "text": " Ciao  mondo "}]})
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), result)

    def test_missing_audio_is_rejected_without_creating_output(self) -> None:
        with self.assertRaisesRegex(ASRError, "audio file does not exist"):
            transcribe_audio(self.root / "missing.wav", self.output, self.command(VALID_ADAPTER))

        self.assertFalse(self.output.exists())

    def test_empty_audio_is_rejected(self) -> None:
        empty = self.root / "empty.wav"
        empty.touch()

        with self.assertRaisesRegex(ASRError, "audio file is empty"):
            transcribe_audio(empty, self.output, self.command(VALID_ADAPTER))

    def test_missing_adapter_tool_preserves_existing_output(self) -> None:
        self.output.write_text('{"old": true}\n', encoding="utf-8")

        with self.assertRaisesRegex(ASRError, "adapter could not be executed"):
            transcribe_audio(self.audio, self.output, ["definitely-not-an-installed-asr-tool"])

        self.assertEqual(self.output.read_text(encoding="utf-8"), '{"old": true}\n')

    def test_malformed_adapter_output_preserves_existing_output(self) -> None:
        self.output.write_text('{"old": true}\n', encoding="utf-8")

        with self.assertRaisesRegex(ASRError, "invalid JSON"):
            transcribe_audio(self.audio, self.output, self.command(MALFORMED_ADAPTER))

        self.assertEqual(self.output.read_text(encoding="utf-8"), '{"old": true}\n')

    def test_failed_adapter_preserves_existing_output(self) -> None:
        self.output.write_text('{"old": true}\n', encoding="utf-8")

        with self.assertRaisesRegex(ASRError, "failed with exit code 7"):
            transcribe_audio(self.audio, self.output, self.command(FAILED_ADAPTER))

        self.assertEqual(self.output.read_text(encoding="utf-8"), '{"old": true}\n')

    def test_transcript_contract_rejects_missing_timestamp(self) -> None:
        with self.assertRaisesRegex(ASRError, r"segments\[0\].start"):
            validate_transcript({"segments": [{"text": "missing timestamp"}]})

    def test_cli_transcribe_invokes_adapter_command(self) -> None:
        adapter = self.root / "adapter.py"
        adapter.write_text(VALID_ADAPTER, encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "media_distill",
                "transcribe",
                str(self.audio),
                "--output",
                str(self.output),
                "--adapter-command",
                sys.executable,
                str(adapter),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("transcribed:", result.stdout)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8"))["segments"][0]["text"], " Ciao  mondo ")


if __name__ == "__main__":
    unittest.main()
