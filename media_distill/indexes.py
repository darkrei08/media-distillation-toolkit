"""Portable Markdown/JSON indexes (MD-13/#27 cross-course, MD-15/#29
second-brain): pure dict builders plus a generator that reads a course-repo
layout (catalog/ + courses/<id>/ + knowledge/) and writes generated/
indexes. No graph/vector database, no network."""
from __future__ import annotations

import json
from pathlib import Path


def _key(text: object) -> str:
    return " ".join(str(text or "").lower().split())


def _subject(text: object) -> str:
    return " ".join(_key(text).split()[:4])


def build_cross_course_index(claims_by_course: dict[str, list[dict]]) -> dict:
    """Merge identical claim texts across courses; surface same-subject
    divergent texts under `divergent` (preserved, never merged away)."""
    concepts: dict[str, dict] = {}
    subjects: dict[str, list[dict]] = {}
    for course_id, claims in (claims_by_course or {}).items():
        for claim in claims if isinstance(claims, list) else []:
            if not isinstance(claim, dict):
                continue
            ref = {"course_id": str(course_id), "text": claim.get("text"),
                   "attribution": claim.get("attribution", "creator")}
            key = _key(claim.get("text"))
            if not key:
                continue
            entry = concepts.setdefault(key, {"concept": key, "courses": [], "claim_refs": []})
            if str(course_id) not in entry["courses"]:
                entry["courses"].append(str(course_id))
            entry["claim_refs"].append(ref)
            subjects.setdefault(_subject(claim.get("text")), []).append(ref)
    divergent = []
    for subject, refs in sorted(subjects.items()):
        if len({_key(r["text"]) for r in refs}) > 1:
            divergent.append({"subject": subject, "claim_refs": refs,
                              "resolution": "preserved_for_human_review"})
    return {
        "concepts": [concepts[k] for k in sorted(concepts)],
        "divergent": divergent,
    }


def generate_second_brain_indexes(root: Path) -> dict:
    """Write generated/second-brain-index.{json,md} into a course repo."""
    root = Path(root)
    catalog = json.loads((root / "catalog" / "sources.json").read_text(encoding="utf-8"))
    courses = json.loads((root / "catalog" / "courses.json").read_text(encoding="utf-8"))["courses"]

    def _count(name: str) -> int:
        path = root / "knowledge" / name
        if not path.is_file():
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, list) else 0

    course_rows = []
    for course in courses:
        cid = course["id"]
        lessons = sorted(p.name for p in (root / "courses" / cid / "lessons").glob("*.md")) \
            if (root / "courses" / cid / "lessons").is_dir() else []
        course_rows.append({"course_id": cid, "title": course.get("title", cid), "lessons": lessons})
    index = {
        "schema_version": 1,
        "catalog_sources": len(catalog.get("sources", [])),
        "memberships": len(catalog.get("memberships", [])),
        "courses": course_rows,
        "evidence_entries": _count("evidence.json"),
        "claims": _count("claims.json"),
    }
    out_dir = root / "generated"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "second-brain-index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# Second Brain index (generated)", ""]
    lines += [f"- {c['course_id']}: {len(c['lessons'])} lessons "
              f"({', '.join(c['lessons'][:3])}{'...' if len(c['lessons']) > 3 else ''})" for c in course_rows]
    lines += ["", f"Evidence entries: {index['evidence_entries']} | Claims: {index['claims']} | "
              f"Catalog sources: {index['catalog_sources']}", ""]
    (out_dir / "second-brain-index.md").write_text("\n".join(lines), encoding="utf-8")
    index["written"] = ["generated/second-brain-index.json", "generated/second-brain-index.md"]
    return index
