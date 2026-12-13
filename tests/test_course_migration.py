import json
import tempfile
import unittest
from pathlib import Path

from media_distill.contracts import (
    validate_course,
    validate_creator,
    validate_membership,
    validate_source_entry,
)

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLtest"


def _synthetic_course_repo(root: Path, count: int = 24) -> Path:
    playlist = [
        {
            "id": f"VID{i:08d}",
            "title": f"Lesson {i}",
            "url": f"https://www.youtube.com/watch?v=VID{i:08d}",
            "source": PLAYLIST_URL,
            "topic": "topic",
            "evidence_status": "metadata-verified",
        }
        for i in range(1, count + 1)
    ]
    sources = [
        {
            "id": e["id"],
            "platform": "youtube",
            "platform_id": e["id"],
            "key": f"youtube:{e['id']}",
            "title": e["title"],
            "url": e["url"],
            "source": e["source"],
            "topic": e["topic"],
            "evidence_status": e["evidence_status"],
            "state": "discovered",
            "transcript_origin": "none",
        }
        for e in playlist
    ]
    memberships = [
        {"course_id": "course-a", "source_key": f"youtube:{e['id']}", "position": i}
        for i, e in enumerate(playlist, 1)
    ]
    (root / "sources").mkdir(parents=True)
    (root / "catalog").mkdir(parents=True)
    (root / "sources" / "playlist.json").write_text(json.dumps(playlist), encoding="utf-8")
    (root / "catalog" / "sources.json").write_text(
        json.dumps({"schema_version": 1, "sources": sources, "memberships": memberships}),
        encoding="utf-8",
    )
    (root / "catalog" / "creator.json").write_text(
        json.dumps({"schema_version": 1, "id": "creator-a", "name": "Creator A"}),
        encoding="utf-8",
    )
    (root / "catalog" / "courses.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "courses": [{"id": "course-a", "creator_id": "creator-a", "playlist_url": PLAYLIST_URL}],
            }
        ),
        encoding="utf-8",
    )
    return root


class CourseMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = _synthetic_course_repo(Path(self._tmp.name))
        self.catalog = json.loads(
            (self.repo / "catalog" / "sources.json").read_text(encoding="utf-8")
        )
        self.playlist = json.loads(
            (self.repo / "sources" / "playlist.json").read_text(encoding="utf-8")
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_catalog_preserves_all_playlist_entries(self) -> None:
        catalog_ids = [s["id"] for s in self.catalog["sources"]]
        playlist_ids = [e["id"] for e in self.playlist]
        self.assertEqual(catalog_ids, playlist_ids)
        self.assertEqual(len(catalog_ids), 24)

    def test_catalog_entries_validate(self) -> None:
        for entry in self.catalog["sources"]:
            self.assertEqual(validate_source_entry(entry), [], entry["id"])

    def test_memberships_cover_every_source_once(self) -> None:
        memberships = self.catalog["memberships"]
        for membership in memberships:
            self.assertEqual(validate_membership(membership), [], membership)
        keys = [m["source_key"] for m in memberships]
        self.assertEqual(len(keys), len(set(keys)))
        source_keys = {s["key"] for s in self.catalog["sources"]}
        self.assertEqual(set(keys), source_keys)
        positions = sorted(m["position"] for m in memberships)
        self.assertEqual(positions, list(range(1, len(memberships) + 1)))

    def test_creator_and_course_validate(self) -> None:
        creator = json.loads(
            (self.repo / "catalog" / "creator.json").read_text(encoding="utf-8")
        )
        courses = json.loads(
            (self.repo / "catalog" / "courses.json").read_text(encoding="utf-8")
        )
        self.assertEqual(validate_creator(creator), [])
        for course in courses["courses"]:
            self.assertEqual(validate_course(course), [])


if __name__ == "__main__":
    unittest.main()
