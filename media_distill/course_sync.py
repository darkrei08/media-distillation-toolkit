"""Sync a public course playlist into a provenance-first docs repository.

Used by GitHub Actions: fetch playlist subtitles with yt-dlp, distill them
with the CLI pipeline, and regenerate per-video notes in the docs repo.
Media and full transcripts stay in the runner workspace; only derived
notes (timestamps, short excerpts, content hashes) reach the repository.
Videos without downloadable subtitles fall back to the single local ASR
adapter contract (`media_distill.asr` + `scripts/faster_whisper_adapter.py`,
MD-ASR-01) and are otherwise reported as pending transcription; this module
imports only the standard library.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from .asr import transcribe_audio
from .cli import _error_label, _gate_source_url, _scope_url
from .contracts import PROCESSING_STAGES, processing_fingerprint, source_entry, stage_staleness, validate_source_entry
from .rights_gate import check_enqueue

def topic_for(title: str, config: dict | None = None) -> tuple[str, list[str]]:
    """First matching topic rule wins; rules come from course config (MD-03)."""
    cfg = config or {}
    lowered = title.lower()
    for rule in cfg.get("topics", []):
        any_of = rule.get("any_of", [])
        all_of = rule.get("all_of", [])
        if not any_of and not all_of:
            continue
        if all_of and not all(key in lowered for key in all_of):
            continue
        if any_of and not any(key in lowered for key in any_of):
            continue
        return rule["topic"], list(rule.get("docs", []))
    return cfg.get("default_topic", "lesson"), list(cfg.get("default_docs", []))

def fmt_ms(ms: int) -> str:
    s = ms // 1000
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _esc(text: str) -> str:
    return text.replace("|", "¦").replace("\n", " ").strip()


def _chapters(records: list[dict]) -> list[list[dict]]:
    out: list[list[dict]] = []
    start = 0
    for i in range(1, len(records) + 1):
        split = i == len(records) or records[i]["start_ms"] - records[i - 1]["end_ms"] > 15000 or records[i]["start_ms"] - records[start]["start_ms"] >= 300_000
        if split:
            out.append(records[start:i])
            start = i
    return out


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


_STAGE_RANK = {name: i for i, name in enumerate(PROCESSING_STAGES)}
_TRANSCRIBED_RANK = _STAGE_RANK["transcribed"]
_COURSE_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
HUMAN_EDITED_MARKER = "<!-- human-edited -->"


def _validate_source_id(vid: object) -> str:
    # Safe alphabet only: ids are interpolated into glob patterns and file
    # names, so glob metacharacters (* ? [ ]) and separators must never
    # reach those call sites (wave-3 round-2 review).
    if not isinstance(vid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", vid or ""):
        raise ValueError(f"unsafe source id: {vid!r}")
    return vid


def _safe_stem(vid: str) -> str:
    """Filesystem-safe, case-insensitive-FS-unique stem for a source id.

    Lowercase safe ids pass through unchanged. Anything else (uppercase,
    punctuation) is lowercased, sanitized and suffixed with a content hash
    of the exact id, so `AbC123` and `aBc123` never collide and no path
    traversal is possible.
    """
    _validate_source_id(vid)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", vid)
    if safe == vid and vid == vid.lower():
        return vid
    digest = hashlib.sha256(vid.encode("utf-8")).hexdigest()[:10]
    return f"{safe.lower()}-{digest}"


def _note_filename(vid: str) -> str:
    return f"{_safe_stem(vid)}.md"


def _course_id(config: dict | None) -> str | None:
    cid = (config or {}).get("course_id")
    if cid is None:
        return None
    if not isinstance(cid, str) or not _COURSE_SLUG.match(cid):
        raise ValueError(f"invalid course_id: {cid!r}")
    return cid


def _attempt_fingerprint(entry: dict, config: dict | None, *, origin: str, artifact_hash: str) -> str:
    cfg = config or {}
    languages = cfg.get("languages") or ([cfg["asr_language"]] if cfg.get("asr_language") else [])
    return processing_fingerprint(
        source_key=f"youtube:{entry['id']}",
        artifact_hash=artifact_hash,
        language="|".join(str(x) for x in languages),
        asr_model=os.environ.get("COURSE_ASR_MODEL", "small") if origin == "asr" else "",
        origin=origin,
        config_fingerprint=str(entry.get("config_fingerprint", "")),
        adapter_version="faster-whisper-adapter-1" if origin == "asr" else "yt-dlp-captions-1",
    )


def _apply_attempt(rec: dict, entry: dict, config: dict | None) -> dict:
    """Merge one attempt into a catalog record (W3-3).

    `state` always reflects the latest attempt; `last_success_*` fields
    preserve the last fully transcribed artifact so a failed/pending
    re-attempt never destroys a valid previous result. A changed
    fingerprint marks the preserved artifact `stale`.
    """
    incoming_state = entry.get("state")
    incoming_origin = entry.get("transcript_origin")
    incoming_hash = entry.get("transcript_hash")
    fingerprint = _attempt_fingerprint(entry, config, origin=incoming_origin or "none", artifact_hash=incoming_hash or "")
    rec["attempt_fingerprint"] = fingerprint
    stale_stages = stage_staleness(rec, {
        "transcript_hash": incoming_hash, "artifact_hash": incoming_hash,
        "origin": incoming_origin,
        "config_fingerprint": str(entry.get("config_fingerprint", "")) or None,
    })
    if stale_stages:
        rec["stale_stages"] = stale_stages
    else:
        rec.pop("stale_stages", None)
    previous_state = rec.get("state")
    if incoming_state is not None:
        rec["state"] = incoming_state
    transcribed = incoming_state is not None and _STAGE_RANK.get(incoming_state, -1) >= _TRANSCRIBED_RANK and bool(incoming_hash)
    if transcribed:
        if incoming_hash == rec.get("last_success_transcript_hash") and fingerprint == rec.get("last_success_fingerprint"):
            # Same artifact re-presented (e.g. generate_docs re-reading the
            # manifest written before the distilled upgrade): never regress
            # the recorded state below the last successful stage.
            current = previous_state or incoming_state
            if _STAGE_RANK.get(current, -1) > _STAGE_RANK.get(incoming_state, -1):
                incoming_state = current
                rec["state"] = current
        rec["transcript_origin"] = incoming_origin
        rec["transcript_hash"] = incoming_hash
        rec["last_success_state"] = incoming_state
        rec["last_success_transcript_hash"] = incoming_hash
        rec["last_success_origin"] = incoming_origin
        rec["last_success_fingerprint"] = fingerprint
        rec.pop("stale", None)
        rec.pop("stale_stages", None)
    else:
        last_hash = rec.get("last_success_transcript_hash")
        if last_hash:
            rec["transcript_hash"] = last_hash
            rec["transcript_origin"] = rec.get("last_success_origin", "none")
            if fingerprint != rec.get("last_success_fingerprint"):
                rec["stale"] = True
    return rec


def _catalog_record(record: dict, vid: str) -> dict:
    rec = dict(record)
    rec.setdefault("platform", "youtube")
    rec.setdefault("platform_id", vid)
    rec.setdefault("key", f"youtube:{vid}")
    rec.setdefault("state", "discovered")
    rec.setdefault("transcript_origin", "none")
    return rec


def _merge_playlist(repo: Path, entries: list[dict], playlist_url: str, config: dict | None = None) -> list[dict]:
    """Union with the existing catalog (lossless, MD-04) per attempt state.

    Legacy mode (no course_id in config): `sources/playlist.json` is the
    single course view, as before. Multi-course mode: the global
    `catalog/sources.json` owns source identities + memberships, and each
    course owns only its view at `courses/<id>/sources/playlist.json`.
    Syncing one course never touches another course's view or memberships.
    """
    course_id = _course_id(config)
    for entry in entries:
        _validate_source_id(entry.get("id"))
    if course_id is not None:
        return _merge_multi_course(repo, entries, playlist_url, config or {}, course_id)
    playlist_path = repo / "sources" / "playlist.json"
    existing = _read_json(playlist_path) if playlist_path.is_file() else []
    if not isinstance(existing, list):
        raise ValueError("sources/playlist.json must be a JSON array")
    by_id = {e["id"]: e for e in existing if isinstance(e, dict) and "id" in e}
    merged: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        vid = entry["id"]
        seen.add(vid)
        if vid in by_id:
            rec = _catalog_record(by_id[vid], vid)
            rec["title"] = entry.get("title", rec.get("title", vid))
            rec["url"] = entry.get("url", rec.get("url", ""))
            rec = _apply_attempt(rec, entry, config)
        else:
            topic, _docs = topic_for(entry["title"], config)
            rec = source_entry(
                "youtube", vid, entry["title"], entry["url"],
                source_url=entry.get("source", playlist_url), topic=topic,
                state=entry.get("state", "discovered"),
                transcript_origin=entry.get("transcript_origin", "none"),
            )
            rec = _apply_attempt(rec, entry, config)
        errors = validate_source_entry(rec)
        if errors:
            raise ValueError(f"invalid catalog entry {vid}: {errors}")
        merged.append(rec)
    for vid, old in by_id.items():
        if vid not in seen:
            merged.append(_catalog_record(old, vid))
    playlist_path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(playlist_path, merged)
    return merged


def _merge_multi_course(repo: Path, entries: list[dict], playlist_url: str, config: dict, course_id: str) -> list[dict]:
    catalog_path = repo / "catalog" / "sources.json"
    catalog = _read_json(catalog_path) if catalog_path.is_file() else {"schema_version": 1, "sources": [], "memberships": []}
    if not isinstance(catalog, dict) or not isinstance(catalog.get("sources"), list):
        raise ValueError("catalog/sources.json must be an object with a sources array")
    sources_by_key: dict[str, dict] = {}
    for source in catalog["sources"]:
        if isinstance(source, dict) and source.get("key"):
            sources_by_key[source["key"]] = _catalog_record(source, source.get("platform_id") or source["key"].split(":", 1)[-1])
    # Seed identities from a legacy playlist when the catalog is still empty
    # (pre-migration repos); memberships are NOT guessed from it.
    if not sources_by_key:
        legacy = repo / "sources" / "playlist.json"
        if legacy.is_file():
            legacy_entries = _read_json(legacy)
            if isinstance(legacy_entries, list):
                for old in legacy_entries:
                    if isinstance(old, dict) and old.get("id"):
                        rec = _catalog_record(old, old["id"])
                        sources_by_key[rec["key"]] = rec
    memberships = [m for m in catalog.get("memberships", []) if isinstance(m, dict) and m.get("course_id") and m.get("source_key")]
    own = {m["source_key"]: dict(m) for m in memberships if m["course_id"] == course_id}
    others = [m for m in memberships if m["course_id"] != course_id]
    for position, entry in enumerate(entries, 1):
        vid = entry["id"]
        key = f"youtube:{vid}"
        if key in sources_by_key:
            rec = dict(sources_by_key[key])
            rec["title"] = entry.get("title", rec.get("title", vid))
            rec["url"] = entry.get("url", rec.get("url", ""))
            rec = _apply_attempt(rec, entry, config)
        else:
            topic, _docs = topic_for(entry["title"], config)
            rec = source_entry(
                "youtube", vid, entry["title"], entry["url"],
                source_url=entry.get("source", playlist_url), topic=topic,
                state=entry.get("state", "discovered"),
                transcript_origin=entry.get("transcript_origin", "none"),
            )
            rec = _apply_attempt(rec, entry, config)
        errors = validate_source_entry(rec)
        if errors:
            raise ValueError(f"invalid catalog entry {vid}: {errors}")
        sources_by_key[key] = rec
        membership = own.get(key, {"course_id": course_id, "source_key": key})
        membership["position"] = position
        own[key] = membership
    all_memberships = others + [own[k] for k in sorted(own, key=lambda k: int(own[k].get("position", 0)))]
    _write_json(catalog_path, {
        "schema_version": 1,
        "sources": [sources_by_key[k] for k in sorted(sources_by_key)],
        "memberships": all_memberships,
    })
    course_sources = [sources_by_key[m["source_key"]] for m in own.values() if m["source_key"] in sources_by_key]
    course_sources.sort(key=lambda s: int(own[s["key"]].get("position", 0)))
    course_dir = repo / "courses" / course_id
    _write_json(course_dir / "sources" / "playlist.json", course_sources)
    course_meta = course_dir / "course.json"
    if not course_meta.is_file():
        _write_json(course_meta, {"schema_version": 1, "id": course_id, "playlist_url": playlist_url})
    return course_sources


def _find_srt(proj: Path, video_id: str) -> Path | None:
    input_dir = proj / "input"
    candidates = [input_dir / f"{video_id}.it.srt", input_dir / f"{video_id}.srt"]
    candidates += sorted(input_dir.glob(f"{video_id}.*.srt"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _note_text(video: dict, topic: str, docs: list[str], srt_path: Path, srt_hash: str,
               records: list[dict], timed_hash: str, playlist_url: str, retrieval_date: str) -> str:
    vid = video["id"]
    origin = video.get("transcript_origin", "downloaded")
    if origin == "asr":
        input_line = "- Input type: `asr` (local ASR transcript generated with the faster-whisper adapter in CI; NOT creator captions; distilled locally in the runner; not redistributed)"
        tool_line = f"- Tool/model: `media-distill subtitles+timed` + faster-whisper adapter (ASR fallback), {len(records)} timed records, transcript_timed_hash `{timed_hash[:16]}...`"
        confidence_line = "- Confidence: `medium` (local ASR transcript; terminology not yet human-reviewed)"
    else:
        input_line = "- Input type: `captions` (subtitles fetched by yt-dlp in CI, distilled locally in the runner; not redistributed)"
        tool_line = f"- Tool/model: `micio-distill subtitles+timed`, {len(records)} timed records, transcript_timed_hash `{timed_hash[:16]}...`"
        confidence_line = "- Confidence: `medium` (automatic captions; terminology not yet human-reviewed)"
    lines = [
        f"# Video distillation: {video['title']}", "",
        "## Provenance", "",
        f"- Video ID: `{vid}`",
        f"- Video URL: `{video['url']}`",
        f"- Playlist/source URL: `{playlist_url}`",
        f"- Retrieval date: `{retrieval_date}`",
        input_line,
        f"- Input location or content hash: `local-only input/{srt_path.name}`, sha256 `{srt_hash}`",
        tool_line,
        "",
        "## Evidence status", "",
        confidence_line,
        "- Verification status: `pending`",
        "- Reviewer: `automated distillation, pending human review`",
        "- Verification date: `pending`",
        "",
        "## Timestamped notes", "",
        "| Timestamp | Note or claim | Evidence excerpt/reference | Confidence | Verification status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for chapter in _chapters(records):
        first = chapter[0]
        cand = max(chapter[:15], key=lambda r: len(r.get("text", "")))
        excerpt = _esc(cand.get("text", ""))[:150]
        lines.append(
            f"| `{fmt_ms(first['start_ms'])}` | Chapter window {fmt_ms(first['start_ms'])}-{fmt_ms(chapter[-1]['end_ms'])}, {len(chapter)} timed segments ({topic}) | \"{excerpt}\" | `medium` | `pending` |"
        )
    lines += ["", "## Open questions", "", "- Human verification of chapter notes, terminology, and code shown on screen is pending.", "",
              "## Sources", "", f"- Video: {video['url']}"]
    for link in docs:
        lines.append(f"- Official documentation: {link}")
    lines.append("")
    return "\n".join(lines)


def _existing_lesson_path(lessons_dir: Path, vid: str) -> Path | None:
    """Lesson file already carrying this video's provenance (migrated
    numbered notes): reuse it instead of minting a duplicate <id>.md."""
    marker = f"- Video ID: `{vid}`"
    if not lessons_dir.is_dir():
        return None
    for candidate in sorted(lessons_dir.glob("*.md")):
        try:
            head = candidate.read_text(encoding="utf-8")[:4096]
        except OSError:
            continue
        if marker in head:
            return candidate
    return None


def _distilled_dir(proj: Path, video_id: str) -> Path | None:
    root = proj / "distilled"
    if not root.is_dir():
        return None
    for candidate in sorted(root.glob(f"{video_id}.*")):
        if candidate.is_dir() and (candidate / "segments.json").is_file():
            return candidate
    return None


def generate_docs(repo: Path, proj: Path, *, playlist_url: str, config: dict | None = None,
                  retrieval_date: str | None = None) -> dict:
    """Regenerate playlist, per-video notes, course map, practices and glossary.

    A per-video note whose recorded subtitle hash still matches is left
    untouched, so scheduled runs only rewrite genuinely changed lessons.
    """
    retrieval_date = retrieval_date or date.today().isoformat()
    manifest = _read_json(proj / "manifests" / "playlist.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("videos"), list):
        raise ValueError("project manifest must be an object with a videos array")
    entries = manifest["videos"]
    merged = _merge_playlist(repo, entries, playlist_url, config)
    by_id = {e["id"]: e for e in merged}
    course_id = _course_id(config)
    if course_id is not None:
        course_dir = repo / "courses" / course_id
        lessons_dir = course_dir / "lessons"
        map_path = course_dir / "course-map.md"
        practices_path = course_dir / "knowledge" / "practices.md"
        glossary_path = course_dir / "knowledge" / "glossary.md"
        lessons_link_prefix = "lessons"
        notes_link_prefix = "courses/" + course_id + "/lessons"
    else:
        course_dir = None
        lessons_dir = repo / "distillations" / "videos"
        map_path = repo / "distillations" / "course-map.md"
        practices_path = repo / "distillations" / "practices.md"
        glossary_path = repo / "distillations" / "glossary.md"
        lessons_link_prefix = "videos"
        notes_link_prefix = "distillations/videos"
    lessons_dir.mkdir(parents=True, exist_ok=True)
    written = skipped = preserved_human = 0
    rows_map: list[tuple[int, str, str, str, str]] = []
    for n, video in enumerate(entries, 1):
        vid = _validate_source_id(video["id"])
        topic = by_id[vid].get("topic") or topic_for(video["title"], config)[0]
        _ignored, docs = topic_for(video["title"], config)
        srt_path = _find_srt(proj, vid)
        if srt_path is None:
            continue
        ddir = _distilled_dir(proj, vid)
        if ddir is None:
            continue
        srt_hash = hashlib.sha256(srt_path.read_bytes()).hexdigest()
        fname = _note_filename(vid)
        note_path = _existing_lesson_path(lessons_dir, vid) or (lessons_dir / fname)
        fname = note_path.name
        rows_map.append((n, topic, video["title"], fname, vid))
        if note_path.is_file():
            existing_note = note_path.read_text(encoding="utf-8")
            if HUMAN_EDITED_MARKER in existing_note:
                # Human-reviewed content is never silently overwritten (W3-9).
                preserved_human += 1
                skipped += 1
                continue
            if srt_hash in existing_note:
                skipped += 1
                continue
        seg = _read_json(ddir / "segments.json")
        cit = _read_json(ddir / "citations.json")
        text = _note_text(by_id[vid], topic, docs, srt_path, srt_hash, seg["records"],
                          cit["transcript_timed_hash"], playlist_url, retrieval_date)
        note_path.write_text(text, encoding="utf-8")
        written += 1
    cfg = config or {}
    intro_template = cfg.get("course_map_intro") or "Playlist metadata is verified for all {count} entries. Per-video notes are transcript-derived but pending human verification. Full transcripts are never redistributed (see `NOTICE.md`)."
    cmap = ["# Course map", "",
            f"**Evidence boundary:** {intro_template.format(count=len(merged))}", "",
            "| Sequence | Topic | Observation | Evidence status |",
            "| --- | --- | --- | --- |"]
    observations = cfg.get("observations_by_video", {})
    for n, topic, title, fname, vid in rows_map:
        obs = observations.get(vid) or f"Title-derived focus: {title.split('|')[0].strip()}"
        cmap.append(f"| {n:02d} | [{topic}]({lessons_link_prefix}/{fname}) | {_esc(obs)} | Metadata verified; captions distilled, notes pending |")
    cmap += [""]
    if cfg.get("code_observations_md"):
        cmap += ["## Code-derived architecture observations", "", cfg["code_observations_md"], ""]
    cmap += ["## Not yet supported", "",
             f"Human-verified transcript claims. Per-video notes in `{notes_link_prefix}/` are automated first-pass distillations: timestamps and excerpts come from fetched captions, confidence is medium, and verification is pending a human reviewer.", ""]
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text("\n".join(cmap), encoding="utf-8")
    extra_practices = cfg.get("extra_practices", [])
    if practices_path.is_file() and extra_practices:
        practices = practices_path.read_text(encoding="utf-8")
        if extra_practices[0].get("practice", "") not in practices:
            marker = cfg.get("practices_marker", "\n## Verification rule")
            add = "".join(
                f"| {item.get('practice', '')} | {item.get('source', '')} | {item.get('evidence', '')} |\n"
                for item in extra_practices
            )
            practices = practices.replace(marker, "\n" + add + marker)
            practices_path.write_text(practices, encoding="utf-8")
    glossary_md = cfg.get("glossary_md") or "# Glossary\n\nNo curated terms yet.\n"
    glossary_human = glossary_path.is_file() and HUMAN_EDITED_MARKER in glossary_path.read_text(encoding="utf-8")
    if not glossary_human and (not glossary_path.is_file() or glossary_path.read_text(encoding="utf-8") != glossary_md):
        glossary_path.parent.mkdir(parents=True, exist_ok=True)
        glossary_path.write_text(glossary_md, encoding="utf-8")
    if course_id is not None and course_dir is not None:
        by_state: dict[str, int] = {}
        for entry in merged:
            by_state[entry.get("state", "discovered")] = by_state.get(entry.get("state", "discovered"), 0) + 1
        _write_json(course_dir / "progress.json", {
            "schema_version": 1,
            "course_id": course_id,
            "retrieval_date": retrieval_date,
            "total": len(merged),
            "by_state": by_state,
            "pending_transcription": by_state.get("pending_transcription", 0),
            "entries": len(merged),
            "notes_written": written,
            "notes_skipped": skipped,
            "notes_preserved_human": preserved_human,
        })
        index_path = repo / "knowledge" / "INDEX.md"
        link_line = f"- [{course_id}](courses/{course_id}/README.md): lessons, practices and glossary under `courses/{course_id}/`."
        if index_path.is_file():
            index_text = index_path.read_text(encoding="utf-8")
            if f"[{course_id}](" not in index_text:
                index_path.write_text(index_text.rstrip() + "\n" + link_line + "\n", encoding="utf-8")
        else:
            index_path.parent.mkdir(parents=True, exist_ok=True)
            index_path.write_text("# Knowledge index\n\n" + link_line + "\n", encoding="utf-8")
    readme_path = repo / "README.md"
    if course_id is None and readme_path.is_file():
        readme = readme_path.read_text(encoding="utf-8")
        total = str(len(merged))
        readme = re.sub(r"\d+ verified playlist entries", f"{total} verified playlist entries", readme)
        readme = re.sub(r"exact \d+ video IDs", f"exact {total} video IDs", readme)
        readme = re.sub(r"Validate all \d+ playlist entries", f"Validate all {total} playlist entries", readme)
        readme = re.sub(r"assert len\(entries\) == \d+", f"assert len(entries) == {total}", readme)
        if "distillations/videos/" not in readme:
            readme = readme.replace(
                "- `distillations/practices.md`:",
                "- `distillations/videos/`: per-video distillation notes from the template (fetched captions, pending human verification).\n- `distillations/glossary.md`: course terminology verified against official docs.\n- `distillations/practices.md`:",
            )
        readme_path.write_text(readme, encoding="utf-8")
    return {"entries": len(merged), "notes_written": written, "notes_skipped": skipped,
            "notes_preserved_human": preserved_human}


def fetch_entries(playlist_url: str) -> list[dict]:
    last_error = "no attempt ran"
    for extra in _client_attempts():
        proc = _yt_dlp(["--dump-single-json", "--flat-playlist", *extra, playlist_url], timeout=600)
        if proc is None:
            continue
        if proc.returncode == 0:
            return _entries_from_payload(json.loads(proc.stdout))
        last_error = (proc.stderr or "").strip()[:300]
        detail = last_error.splitlines()[-1][:200] if last_error else f"exit {proc.returncode}"
        print(f"warn: yt-dlp playlist failed: {detail}", file=sys.stderr)
    raise ValueError(f"yt-dlp playlist fetch failed: {last_error}")


def _entries_from_payload(payload: dict) -> list[dict]:
    entries: list[dict] = []
    for item in payload.get("entries") or []:
        vid = item.get("id")
        if not vid:
            continue
        try:
            _validate_source_id(vid)
        except ValueError:
            print(f"warn: skipping entry with unsafe source id: {vid!r}", file=sys.stderr)
            continue
        entries.append({
            "id": vid,
            "title": item.get("title") or vid,
            "url": item.get("webpage_url") or item.get("url") or f"https://www.youtube.com/watch?v={vid}",
        })
    return entries


# GitHub Actions egress IPs are often bot-walled by YouTube; retrying with
# alternate player clients is the standard yt-dlp CI workaround.
_YT_CLIENT_ATTEMPTS = (
    [],
    ["--extractor-args", "youtube:player_client=android"],
    ["--extractor-args", "youtube:player_client=web"],
)


def _client_attempts() -> tuple[list[str], ...]:
    # Authenticated cookies (when CI provides them) beat the bot wall on
    # datacenter IPs; alternate clients remain as unauthenticated fallbacks.
    attempts: list[list[str]] = []
    cookies_path = os.environ.get("COURSE_COOKIES_PATH")
    if cookies_path:
        attempts.append(["--cookies", cookies_path])
    attempts.extend(_YT_CLIENT_ATTEMPTS)
    return tuple(attempts)


def _yt_dlp(args: list[str], timeout: int) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["yt-dlp", *args], capture_output=True, text=True, timeout=timeout, check=False)
    except OSError:
        return None


def _warn_yt_dlp(entry_id: str, what: str, proc: subprocess.CompletedProcess) -> None:
    detail = (proc.stderr or "").strip()
    last = detail.splitlines()[-1][:200] if detail else f"exit {proc.returncode}"
    print(f"warn: yt-dlp {what} failed for {entry_id}: {last}", file=sys.stderr)


def fetch_subs(entry: dict, dest_dir: Path, sub_langs: str = "it.*|en.*") -> Path | None:
    _validate_source_id(entry["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    # Resumable runs: an SRT from a previous attempt is reused, not re-downloaded.
    for candidate in sorted(dest_dir.glob(f"{entry['id']}.*.srt")) + [dest_dir / f"{entry['id']}.srt"]:
        if candidate.is_file():
            return candidate
    base = ["--skip-download", "--write-subs", "--write-auto-subs", "--write-info-json",
            "--sub-langs", sub_langs, "--sub-format", "srt", "-o", str(dest_dir / "%(id)s.%(ext)s")]
    for extra in _client_attempts():
        proc = _yt_dlp([*base, *extra, entry["url"]], timeout=600)
        if proc is None:
            continue
        if proc.returncode == 0:
            candidates = sorted(dest_dir.glob(f"{entry['id']}.*.srt")) + [dest_dir / f"{entry['id']}.srt"]
            for candidate in candidates:
                if candidate.is_file():
                    return candidate
        else:
            _warn_yt_dlp(entry["id"], "subtitles", proc)
    return None


def _srt_ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _segments_to_srt(segments: list[dict]) -> str:
    lines: list[str] = []
    for i, seg in enumerate(segments, 1):
        start = seg["start_ms"] / 1000 if isinstance(seg.get("start_ms"), int) else float(seg["start"])
        if isinstance(seg.get("end_ms"), int):
            end = seg["end_ms"] / 1000
        elif i < len(segments):
            end = float(segments[i].get("start_ms", 0) / 1000) if isinstance(segments[i].get("start_ms"), int) else float(segments[i]["start"])
        else:
            end = float(seg.get("end", start + 1.0))
        lines.append(f"{i}\n{_srt_ts(start)} --> {_srt_ts(end)}\n{seg['text'].strip()}\n")
    return "\n".join(lines)


def _transcribe_audio(audio_path: Path, srt_path: Path, language: str | None = None) -> None:
    # One ASR adapter contract (MD-ASR-01): media_distill.asr runs the shipped
    # faster-whisper adapter as a subprocess; WhisperX alignment stays an
    # adapter-level upgrade, not a second code path here.
    model_name = os.environ.get("COURSE_ASR_MODEL", "small")
    # Module form: works from an installed wheel, not only a repo checkout.
    cmd = [sys.executable, "-m", "media_distill.asr_adapter", "--model", model_name, "--device", "cpu", "--compute-type", "int8"]
    if language:
        cmd += ["--language", language]
    json_path = srt_path.with_suffix("").with_suffix(".json")
    transcript = transcribe_audio(audio_path, json_path, cmd)
    segments = transcript["segments"]  # type: ignore[assignment]
    srt_path.write_text(_segments_to_srt(segments), encoding="utf-8")  # type: ignore[arg-type]


def fetch_audio(entry: dict, dest_dir: Path) -> Path | None:
    _validate_source_id(entry["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = ["-x", "--audio-format", "m4a", "-o", str(dest_dir / "%(id)s.%(ext)s")]
    for extra in _client_attempts():
        proc = _yt_dlp([*base, *extra, entry["url"]], timeout=1800)
        if proc is None:
            continue
        if proc.returncode == 0:
            for ext in ("m4a", "mp3", "opus", "webm", "ogg"):
                candidate = dest_dir / f"{entry['id']}.{ext}"
                if candidate.is_file():
                    return candidate
        else:
            _warn_yt_dlp(entry["id"], "audio", proc)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="micio-distill-course-sync")
    parser.add_argument("--repo", required=True, type=Path, help="docs repository checkout")
    parser.add_argument("--gate", required=True, type=Path, help="WF-10 rights gate record JSON (validate-first, deny by default)")
    parser.add_argument("--playlist", default=None, help="playlist URL (default: playlist_url from --course-config)")
    parser.add_argument("--course-config", type=Path, default=None, help="creator/course configuration JSON")
    parser.add_argument("--workdir", type=Path, default=None, help="scratch project dir (default: temporary)")
    args = parser.parse_args(argv)
    try:
        config = _read_json(args.course_config) if args.course_config else {}
    except (OSError, ValueError) as error:
        print(f"error: {_error_label(error)}", file=sys.stderr)
        return 1
    if not isinstance(config, dict):
        print("error: course config must be a JSON object", file=sys.stderr)
        return 1
    playlist_url = args.playlist or config.get("playlist_url")
    if not playlist_url:
        print("error: --playlist is required (or playlist_url in --course-config)", file=sys.stderr)
        return 1
    sub_langs = "|".join(f"{lang}.*" for lang in config.get("languages", ["it", "en"]))
    asr_language = config.get("asr_language")
    config_fingerprint = hashlib.sha256(
        json.dumps(config, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    from .cli import main as cli_main

    try:
        gate_record = _read_json(args.gate)
    except (OSError, ValueError) as error:
        print(f"denied: {_error_label(error)}", file=sys.stderr)
        return 1
    ok, reasons = check_enqueue(gate_record, datetime.now(timezone.utc))
    if not ok:
        for reason in reasons:
            print(f"denied: {reason}", file=sys.stderr)
        return 1
    if _scope_url(_gate_source_url(gate_record)) != _scope_url(playlist_url):
        print("denied: gate_does_not_cover_source", file=sys.stderr)
        return 1
    try:
        entries = fetch_entries(playlist_url)
    except (OSError, ValueError) as error:
        print(f"error: {_error_label(error)}", file=sys.stderr)
        return 1
    tmp_ctx = tempfile.TemporaryDirectory(prefix="course-sync-") if args.workdir is None else None
    work = Path(tmp_ctx.name) if tmp_ctx is not None else args.workdir
    try:
        proj = work / "project"
        input_dir = proj / "input"
        input_dir.mkdir(parents=True, exist_ok=True)
        enriched: list[dict] = []
        distilled_entries: list[dict] = []
        pending: list[str] = []
        for entry in entries:
            rec = dict(entry)
            rec["config_fingerprint"] = config_fingerprint
            srt_path = fetch_subs(entry, input_dir, sub_langs=sub_langs)
            origin = "downloaded"
            if srt_path is None:
                audio_path = fetch_audio(entry, input_dir)
                if audio_path is not None:
                    asr_srt = input_dir / f"{entry['id']}.asr.srt"
                    try:
                        _transcribe_audio(audio_path, asr_srt, language=asr_language)
                        srt_path = asr_srt
                        origin = "asr"
                    except Exception as error:  # ASR is best-effort fallback
                        print(f"warn: ASR failed for {entry['id']}: {_error_label(error)}", file=sys.stderr)
            if srt_path is None:
                pending.append(entry["id"])
                rec["state"] = "pending_transcription"
                rec["transcript_origin"] = "none"
            else:
                if srt_path.name == f"{entry['id']}.asr.srt":
                    origin = "asr"
                rec["state"] = "transcribed"
                rec["transcript_origin"] = origin
                rec["transcript_hash"] = hashlib.sha256(srt_path.read_bytes()).hexdigest()
                distilled_entries.append(rec)
            enriched.append(rec)
        # Lossless catalog first (MD-04): every discovered entry persists
        # with its state, even when acquisition or processing partially fails.
        _merge_playlist(args.repo, enriched, playlist_url, config)
        if not distilled_entries:
            print(f"course-sync: catalog retained, pending_transcription={pending}")
            print("error: no subtitles fetched for any playlist entry", file=sys.stderr)
            return 1
        manifest_dir = proj / "manifests"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        _write_json(manifest_dir / "playlist.json", {"source_url": playlist_url, "videos": distilled_entries})
        rc = cli_main(["run", str(proj)])
        if rc != 0:
            print("course-sync: processing failed; docs not regenerated", file=sys.stderr)
            return rc
        for rec in enriched:
            if rec.get("state") == "transcribed":
                rec["state"] = "distilled"
        _merge_playlist(args.repo, enriched, playlist_url, config)
        still_ok, still_reasons = check_enqueue(gate_record, datetime.now(timezone.utc))
        if not still_ok:
            for reason in still_reasons:
                print(f"denied: {reason}", file=sys.stderr)
            print("course-sync: gate expired or invalid before publication; docs not published", file=sys.stderr)
            return 1
        if gate_record.get("intended_use") != "publication":
            print("course-sync: publication not authorized (intended_use != publication); docs not published")
            return 3
        summary = generate_docs(args.repo, proj, playlist_url=playlist_url, config=config)
        print(f"course-sync: {summary} pending_transcription={pending}")
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

if __name__ == "__main__":
    raise SystemExit(main())
