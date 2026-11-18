import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from media_distill import PinchflatClient, PinchflatError, reconcile, validate_manifest
from media_distill.pinchflat import DOWNLOADED, FAILED, PENDING, PinchflatMedia

URL_A = "https://example.test/watch?v=alpha"
URL_B = "https://example.test/watch?v=beta"
USERNAME = "operator"
PASSWORD = "test-password"
ROOT = Path(__file__).parents[1]


class _Recorder(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self._respond()

    def do_POST(self):
        self._respond()

    def _respond(self):
        parsed = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        request = {
            "method": self.command,
            "path": parsed.path,
            "query": dict(parse_qsl(parsed.query)),
            "authorization": self.headers.get("Authorization"),
            "body": json.loads(body) if body else None,
        }
        self.server.requests.append(request)
        status, payload = self.server.responder(request)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class FakePinchflat(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
        self.server.daemon_threads = True
        self.server.requests = []
        self.server.responder = lambda request: (200, {})
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def client(self):
        return PinchflatClient(self.base_url, USERNAME, PASSWORD, media_profile_id=3, timeout=5)


def downloaded_media(**overrides: Any) -> dict[str, Any]:
    item = {
        "id": 7,
        "title": "Alpha",
        "original_url": URL_A,
        "media_filepath": "/downloads/Shows/alpha.mp4",
        "media_size_bytes": 1024,
        "media_downloaded_at": "2026-11-18T10:00:00Z",
        "subtitle_filepaths": [["it", "/downloads/Shows/alpha.it.vtt"]],
        "last_error": None,
        "error_type": None,
    }
    item.update(overrides)
    return item


class ClientTests(FakePinchflat):
    def test_lists_media_with_basic_auth_and_maps_download_state(self):
        self.server.responder = lambda request: (200, {"data": [downloaded_media()]})

        items = self.client().list_media()

        self.assertEqual(items[0].status, DOWNLOADED)
        self.assertEqual(items[0].artifact_path, "Shows/alpha.mp4")
        self.assertEqual(items[0].subtitle_paths, ("Shows/alpha.it.vtt",))
        request = self.server.requests[-1]
        expected = "Basic " + base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        self.assertEqual(request["authorization"], expected)
        self.assertEqual(request["query"], {"limit": "500"})

    def test_create_source_uses_documented_json_api(self):
        self.server.responder = lambda request: (201, {"id": 12})

        self.assertEqual(self.client().submit([URL_A, URL_B]), 2)

        self.assertEqual([request["path"] for request in self.server.requests], ["/sources", "/sources"])
        self.assertEqual(
            self.server.requests[0]["body"],
            {"source": {"original_url": URL_A, "media_profile_id": 3, "download_media": True}},
        )

    def test_cli_reconcile_uses_truenas_media_root_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "Shows/alpha.mp4"
            artifact.parent.mkdir()
            artifact.write_bytes(b"x" * 1024)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({"source_url": "https://example.test/playlist", "videos": [{"id": "alpha", "title": "Alpha", "url": URL_A}]}))
            output_path = root / "reconciled.json"
            self.server.responder = lambda request: (200, {"data": [downloaded_media()]})
            environment = os.environ.copy()
            environment.update(
                {
                    "PINCHFLAT_URL": self.base_url,
                    "PINCHFLAT_USERNAME": USERNAME,
                    "PINCHFLAT_PASSWORD": PASSWORD,
                    "TRUENAS_MEDIA_ROOT": str(root),
                }
            )
            environment.pop("PINCHFLAT_MEDIA_ROOT", None)

            result = subprocess.run(
                [sys.executable, "-m", "media_distill", "reconcile", str(manifest_path), "--output", str(output_path)],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("reconciled:", result.stdout)
            self.assertTrue(output_path.exists())

    def test_retry_uses_force_download_action(self):
        self.server.responder = lambda request: (202, {"message": "Download job created"})

        result = self.client().retry("7")

        self.assertEqual(result["message"], "Download job created")
        self.assertEqual(self.server.requests[-1]["path"], "/api/media/7/actions/download")

    def test_client_refuses_malformed_media_response(self):
        self.server.responder = lambda request: (200, {"data": "not-a-list"})

        with self.assertRaises(PinchflatError):
            self.client().list_media()

    def test_error_messages_never_contain_password(self):
        self.server.responder = lambda request: (401, {"error": "authentication required"})

        with self.assertRaises(PinchflatError) as caught:
            self.client().list_media()

        self.assertNotIn(PASSWORD, str(caught.exception))


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root))
        artifact = self.root / "Shows/alpha.mp4"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"x" * 1024)

    def media(self, **overrides: Any) -> PinchflatMedia:
        item = PinchflatMedia(
            media_id="7",
            url=URL_A,
            title="Alpha",
            status=DOWNLOADED,
            artifact_path="Shows/alpha.mp4",
            artifact_bytes=1024,
            completed_at="2026-11-18T10:00:00Z",
            error=None,
            subtitle_paths=("Shows/alpha.it.vtt",),
        )
        return PinchflatMedia(**{**item.__dict__, **overrides})

    def manifest(self, **overrides: Any) -> dict[str, Any]:
        record = {"id": "alpha", "title": "Alpha", "url": URL_A}
        record.update(overrides)
        return {"source_url": "https://example.test/playlist", "videos": [record]}

    def test_completed_media_adopts_and_records_relative_filesystem_facts(self):
        result = reconcile(self.manifest(), [self.media(media_id="8", url=URL_B, title="Beta")], self.root)

        adopted = result["videos"][1]
        self.assertEqual(adopted["origin"], "adopted")
        self.assertEqual(adopted["pinchflat_media_id"], "8")
        self.assertEqual(adopted["artifact_path"], "Shows/alpha.mp4")
        self.assertTrue(adopted["platform_subtitles"])

    def test_failed_media_is_stale_without_deleting_existing_record(self):
        result = reconcile(
            self.manifest(artifact_path="Shows/alpha.mp4"),
            [self.media(status=FAILED, error="download failed", artifact_path=None, artifact_bytes=None)],
            self.root,
        )

        record = result["videos"][0]
        self.assertTrue(record["stale"])
        self.assertEqual(record["queue_error"], "download failed")
        self.assertEqual(record["artifact_path"], "Shows/alpha.mp4")

    def test_missing_filesystem_artifact_is_stale(self):
        result = reconcile(self.manifest(), [self.media(artifact_path="missing.mp4")], self.root)

        self.assertTrue(result["videos"][0]["stale"])
        self.assertIn("not present", result["videos"][0]["queue_error"])

    def test_queued_media_never_claims_completion(self):
        result = reconcile(self.manifest(), [self.media(status=PENDING, artifact_path=None, artifact_bytes=None)], self.root)

        self.assertEqual(result["videos"][0]["queue_status"], PENDING)
        self.assertNotIn("artifact_completed_at", result["videos"][0])

    def test_unseen_manifest_record_is_unverified_without_deletion(self):
        result = reconcile(self.manifest(artifact_path="Shows/alpha.mp4"), [], self.root)

        record = result["videos"][0]
        self.assertTrue(record["unverified"])
        self.assertEqual(record["artifact_path"], "Shows/alpha.mp4")

    def test_reconciliation_is_idempotent(self):
        items = [self.media()]
        first = json.dumps(reconcile(self.manifest(), items, self.root), sort_keys=True)
        second = json.dumps(reconcile(json.loads(first), items, self.root), sort_keys=True)
        self.assertEqual(first, second)


class ManifestFieldTests(unittest.TestCase):
    def test_pinchflat_fields_validate(self):
        manifest = {
            "source_url": "https://example.test/playlist",
            "videos": [
                {
                    "id": "alpha",
                    "title": "Alpha",
                    "url": URL_A,
                    "origin": "declared",
                    "pinchflat_media_id": "7",
                    "queue_status": DOWNLOADED,
                    "artifact_path": "Shows/alpha.mp4",
                    "artifact_bytes": 1024,
                    "platform_subtitles": True,
                    "subtitle_paths": ["Shows/alpha.it.vtt"],
                }
            ],
        }
        self.assertEqual(validate_manifest(manifest), [])


if __name__ == "__main__":
    unittest.main()
