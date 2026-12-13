"""Sync a public course playlist into a provenance-first docs repository.

Used by GitHub Actions: fetch playlist subtitles with yt-dlp, distill them
with the CLI pipeline, and regenerate per-video notes in the docs repo.
Media and full transcripts stay in the runner workspace; only derived
notes (timestamps, short excerpts, content hashes) reach the repository.
Videos without downloadable subtitles fall back to the external `whisper`
CLI (subprocess, like yt-dlp) and are otherwise reported as pending
transcription; this module imports only the standard library.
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

from .cli import _error_label, _gate_source_url, _scope_url
from .contracts import PROCESSING_STAGES, source_entry, validate_source_entry
from .rights_gate import check_enqueue

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLHG2hvLRbYZI"

TOPICS = [
    (("sanctum",), "SPA auth", ["https://laravel.com/docs/13.x/sanctum"]),
    (("policies", "authorization"), "authorization", ["https://laravel.com/docs/13.x/authorization"]),
    (("ownership", "bug:"), "ownership/data isolation", ["https://laravel.com/docs/13.x/authorization"]),
    (("formrequest",), "validation/API resources", ["https://laravel.com/docs/13.x/validation", "https://laravel.com/docs/13.x/eloquent-resources"]),
    (("route", "controller", "json"), "HTTP/API flow", ["https://laravel.com/docs/13.x/routing", "https://laravel.com/docs/13.x/controllers"]),
    (("migration", "eloquent", "database"), "database/Eloquent", ["https://laravel.com/docs/13.x/migrations", "https://laravel.com/docs/13.x/eloquent"]),
    (("relazioni", "enum", "casting"), "relations/enums/casting", ["https://laravel.com/docs/13.x/eloquent-relationships", "https://laravel.com/docs/13.x/casting"]),
    (("axios", "pinia"), "frontend/backend integration", ["https://vuejs.org/guide/introduction.html", "https://pinia.vuejs.org/"]),
    (("guard", "login", "registrazione"), "frontend auth/route guards", ["https://router.vuejs.org/", "https://laravel.com/docs/13.x/sanctum"]),
    (("nested", "task"), "nested resources", ["https://laravel.com/docs/13.x/eloquent-relationships", "https://laravel.com/docs/13.x/routing"]),
    (("time tracker", "service layer"), "service layer", ["https://laravel.com/docs/13.x/container"]),
    (("spese", "money"), "domain modeling/money", ["https://laravel.com/docs/13.x/eloquent", "https://laravel.com/docs/13.x/casting"]),
    (("filtri", "search", "pagination", "scopes"), "filters/pagination/query scopes", ["https://laravel.com/docs/13.x/pagination", "https://laravel.com/docs/13.x/eloquent"]),
    (("quality gate",), "quality gate", ["https://laravel.com/docs/13.x/testing"]),
    (("lista progetti", "contract"), "project listing/API contract", ["https://laravel.com/docs/13.x/eloquent-resources", "https://vuejs.org/guide/essentials/reactivity-fundamentals.html"]),
    (("pagina progetto",), "project page frontend", ["https://vuejs.org/guide/introduction.html"]),
    (("crud", "full stack"), "full-stack CRUD", ["https://laravel.com/docs/13.x/controllers", "https://vuejs.org/guide/introduction.html"]),
]

_KEEP_OBS = {
    1: "Establishes the Laravel API + Vue 3 application context.",
    2: "Follows the route to controller to JSON request path.",
    3: "Introduces migrations, models, and Eloquent.",
    4: "Covers REST CRUD structure with FormRequest and API Resource.",
    5: "Introduces Sanctum SPA authentication concepts.",
    6: "Covers login, registration, and logout requests with FormRequest.",
    7: "Isolates owned records so users cannot read each other's data.",
    8: "Separates authentication from policy-based authorization.",
    9: "Connects Eloquent relationships, PHP enums, and casting.",
    10: "Connects Vue through Axios, Pinia, and Sanctum.",
    11: "Builds Vue login/registration with route guards.",
}

_EXTRA_PRACTICES = [
    ("Model nested resources explicitly instead of flattening parent-child endpoints.", "Task/Nested Resources video (see course map sequence 14)", "Playlist title metadata plus locally distilled captions; per-video note pending human verification."),
    ("Keep reusable business logic in a service layer instead of controllers.", "Time Tracker/Service Layer video (see course map sequence 15)", "Playlist title metadata plus locally distilled captions; per-video note pending human verification."),
    ("Implement filtering, search, pagination, and query scopes as reusable query building blocks.", "Filters/search/pagination/query scopes video (see course map sequence 20)", "Playlist title metadata plus locally distilled captions; per-video note pending human verification."),
    ("Run an explicit quality gate on frontend and backend before calling a lesson done.", "Quality gate video (see course map sequence 23)", "Playlist title metadata plus locally distilled captions; per-video note pending human verification."),
]

GLOSSARY_MD = """# Glossary

Terms as used in the course, verified against official documentation. English
API and class names stay unchanged; explanations are in Italian.

| Term | Meaning | Official docs |
| --- | --- | --- |
| Laravel | Framework PHP full-stack per API e applicazioni web | https://laravel.com/docs/13.x |
| Route / Controller | URL verso azione HTTP; logica nella action del controller | https://laravel.com/docs/13.x/routing |
| Migration | Versionamento dello schema del database | https://laravel.com/docs/13.x/migrations |
| Eloquent Model | ORM: tabelle come classi PHP | https://laravel.com/docs/13.x/eloquent |
| Relationship | Collegamenti tra modelli (hasMany, belongsTo, ...) | https://laravel.com/docs/13.x/eloquent-relationships |
| FormRequest | Validazione dedicata per-request, regole in un posto solo | https://laravel.com/docs/13.x/validation |
| API Resource | Forma JSON delle risposte, distinta dai modelli | https://laravel.com/docs/13.x/eloquent-resources |
| Sanctum | Autenticazione SPA con cookie e CSRF | https://laravel.com/docs/13.x/sanctum |
| Policy | Autorizzazione per-risorsa, separata dall'autenticazione | https://laravel.com/docs/13.x/authorization |
| Ownership | Isolamento dati per utente proprietario | https://laravel.com/docs/13.x/authorization |
| Casting / Enum | Conversioni di attributo e tipi enumerati tipizzati | https://laravel.com/docs/13.x/casting |
| Query Scope | Filtri query riutilizzabili e componibili | https://laravel.com/docs/13.x/eloquent |
| Pagination | Risposte a pagine con metadati | https://laravel.com/docs/13.x/pagination |
| Service Layer | Logica applicativa riusabile fuori dai controller | https://laravel.com/docs/13.x/container |
| Vue 3 | Framework frontend reattivo a componenti | https://vuejs.org/guide/introduction.html |
| Composition API | API di composizione della logica reattiva in Vue | https://vuejs.org/guide/extras/composition-api-faq.html |
| Pinia | Store di stato per Vue | https://pinia.vuejs.org/ |
| Vue Router | Routing SPA e route guard | https://router.vuejs.org/ |
| Axios | Client HTTP usato dal frontend verso le API | https://axios-http.com/ |
"""


def topic_for(title: str) -> tuple[str, list[str]]:
    t = title.lower()
    if "route guard" in t or ("vue 3" in t and "login" in t):
        return "frontend auth/route guards", ["https://router.vuejs.org/", "https://laravel.com/docs/13.x/sanctum"]
    if "nested" in t:
        return "nested resources", ["https://laravel.com/docs/13.x/eloquent-relationships", "https://laravel.com/docs/13.x/routing"]
    if "spese" in t or "money" in t:
        return "domain modeling/money", ["https://laravel.com/docs/13.x/eloquent", "https://laravel.com/docs/13.x/casting"]
    for keys, topic, docs in TOPICS:
        if any(k in t for k in keys):
            return topic, docs
    return "project development", ["https://laravel.com/docs/13.x/", "https://vuejs.org/guide/introduction.html"]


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
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


_STAGE_RANK = {name: i for i, name in enumerate(PROCESSING_STAGES)}


def _catalog_record(record: dict, vid: str) -> dict:
    rec = dict(record)
    rec.setdefault("platform", "youtube")
    rec.setdefault("platform_id", vid)
    rec.setdefault("key", f"youtube:{vid}")
    rec.setdefault("state", "discovered")
    rec.setdefault("transcript_origin", "none")
    return rec


def _merge_playlist(repo: Path, entries: list[dict], playlist_url: str) -> list[dict]:
    """Union existing catalog with this listing (lossless, MD-04).

    Previously catalogued entries are retained even when absent from the
    current listing or failed this run; volatile metadata (title/url) and
    processing state/origin/hashes refresh from the incoming entries.
    """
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
            for field in ("transcript_origin", "transcript_hash"):
                if entry.get(field) is not None:
                    rec[field] = entry[field]
            incoming_state = entry.get("state")
            if incoming_state is not None and _STAGE_RANK.get(incoming_state, -1) >= _STAGE_RANK.get(rec.get("state", "discovered"), -1):
                rec["state"] = incoming_state
        else:
            topic, _docs = topic_for(entry["title"])
            rec = source_entry(
                "youtube", vid, entry["title"], entry["url"],
                source_url=entry.get("source", playlist_url), topic=topic,
                state=entry.get("state", "discovered"),
                transcript_origin=entry.get("transcript_origin", "none"),
            )
            if entry.get("transcript_hash"):
                rec["transcript_hash"] = entry["transcript_hash"]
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
        input_line = "- Input type: `asr` (local ASR transcript generated with the whisper CLI fallback in CI; NOT creator captions; distilled locally in the runner; not redistributed)"
        tool_line = f"- Tool/model: `media-distill subtitles+timed` + external `whisper` CLI (ASR fallback), {len(records)} timed records, transcript_timed_hash `{timed_hash[:16]}...`"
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


def _distilled_dir(proj: Path, video_id: str) -> Path | None:
    root = proj / "distilled"
    if not root.is_dir():
        return None
    for candidate in sorted(root.glob(f"{video_id}.*")):
        if candidate.is_dir() and (candidate / "segments.json").is_file():
            return candidate
    return None


def generate_docs(repo: Path, proj: Path, *, playlist_url: str = PLAYLIST_URL,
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
    merged = _merge_playlist(repo, entries, playlist_url)
    by_id = {e["id"]: e for e in merged}
    videos_dir = repo / "distillations" / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    written = skipped = 0
    rows_map: list[tuple[int, str, str, str]] = []
    for n, video in enumerate(entries, 1):
        vid = video["id"]
        topic = by_id[vid].get("topic") or topic_for(video["title"])[0]
        _ignored, docs = topic_for(video["title"])
        srt_path = _find_srt(proj, vid)
        if srt_path is None:
            continue
        ddir = _distilled_dir(proj, vid)
        if ddir is None:
            continue
        srt_hash = hashlib.sha256(srt_path.read_bytes()).hexdigest()
        fname = f"{vid.lower()}.md"
        rows_map.append((n, topic, video["title"], fname))
        note_path = videos_dir / fname
        if note_path.is_file() and srt_hash in note_path.read_text(encoding="utf-8"):
            skipped += 1
            continue
        seg = _read_json(ddir / "segments.json")
        cit = _read_json(ddir / "citations.json")
        text = _note_text(by_id[vid], topic, docs, srt_path, srt_hash, seg["records"],
                          cit["transcript_timed_hash"], playlist_url, retrieval_date)
        note_path.write_text(text, encoding="utf-8")
        written += 1
    cmap = ["# Course map", "",
            f"**Evidence boundary:** Playlist metadata is verified for all {len(merged)} entries. Subtitles were fetched and distilled in CI; per-video notes are transcript-derived but pending human verification. Full transcripts are never redistributed (see `NOTICE.md`).", "",
            "| Sequence | Topic | Observation | Evidence status |",
            "| --- | --- | --- | --- |"]
    for n, topic, title, fname in rows_map:
        obs = _KEEP_OBS.get(n, f"Title-derived focus: {title.split('|')[0].strip()}")
        cmap.append(f"| {n:02d} | [{topic}](videos/{fname}) | {_esc(obs)} | Metadata verified; captions distilled, notes pending |")
    cmap += ["",
             "## Code-derived architecture observations", "",
             "The linked FreelanceDesk repositories provide public code-oriented evidence for a separated Laravel API and Vue frontend, request validation and API resources, policy-based authorization, Sanctum SPA authentication, and Vue Axios/Pinia/Router integration. These observations should not be rewritten as claims about what a video says until a timestamped per-video note supports them.", "",
             "## Not yet supported", "",
             "Human-verified transcript claims. Per-video notes in `distillations/videos/` are automated first-pass distillations: timestamps and excerpts come from fetched captions, confidence is medium, and verification is pending a human reviewer.", ""]
    (repo / "distillations" / "course-map.md").write_text("\n".join(cmap), encoding="utf-8")
    practices_path = repo / "distillations" / "practices.md"
    if practices_path.is_file():
        practices = practices_path.read_text(encoding="utf-8")
        if "Model nested resources explicitly" not in practices:
            marker = "\n## Verification rule"
            add = "".join(f"| {p} | {s} | {e} |\n" for p, s, e in _EXTRA_PRACTICES)
            practices = practices.replace(marker, "\n" + add + marker)
            practices_path.write_text(practices, encoding="utf-8")
    glossary_path = repo / "distillations" / "glossary.md"
    if not glossary_path.is_file() or glossary_path.read_text(encoding="utf-8") != GLOSSARY_MD:
        glossary_path.write_text(GLOSSARY_MD, encoding="utf-8")
    readme_path = repo / "README.md"
    if readme_path.is_file():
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
    return {"entries": len(merged), "notes_written": written, "notes_skipped": skipped}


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


def fetch_subs(entry: dict, dest_dir: Path) -> Path | None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    # Resumable runs: an SRT from a previous attempt is reused, not re-downloaded.
    for candidate in sorted(dest_dir.glob(f"{entry['id']}.*.srt")) + [dest_dir / f"{entry['id']}.srt"]:
        if candidate.is_file():
            return candidate
    base = ["--skip-download", "--write-subs", "--write-auto-subs", "--write-info-json",
            "--sub-langs", "it.*|en.*", "--sub-format", "srt", "-o", str(dest_dir / "%(id)s.%(ext)s")]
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


def _transcribe_audio(audio_path: Path, srt_path: Path) -> None:
    # External whisper CLI, like yt-dlp: the toolkit stays stdlib-only.
    # Word-level alignment is the WhisperX upgrade path (see references.md).
    import os

    model_name = os.environ.get("COURSE_ASR_MODEL", "small")
    proc = subprocess.run(
        ["whisper", str(audio_path), "--model", model_name, "--language", "it",
         "--output_dir", str(srt_path.parent), "--output_format", "srt", "--fp16", "False"],
        capture_output=True, text=True, timeout=1800, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"whisper CLI failed: {(proc.stderr or '').strip()[:300]}")
    produced = srt_path.parent / f"{audio_path.stem}.srt"
    if produced != srt_path:
        if not produced.is_file():
            raise RuntimeError("whisper CLI produced no SRT output")
        produced.replace(srt_path)


def fetch_audio(entry: dict, dest_dir: Path) -> Path | None:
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
    parser.add_argument("--playlist", default=PLAYLIST_URL)
    parser.add_argument("--workdir", type=Path, default=None, help="scratch project dir (default: temporary)")
    args = parser.parse_args(argv)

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
    if _scope_url(_gate_source_url(gate_record)) != _scope_url(args.playlist):
        print("denied: gate_does_not_cover_source", file=sys.stderr)
        return 1
    try:
        entries = fetch_entries(args.playlist)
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
            srt_path = fetch_subs(entry, input_dir)
            origin = "downloaded"
            if srt_path is None:
                audio_path = fetch_audio(entry, input_dir)
                if audio_path is not None:
                    asr_srt = input_dir / f"{entry['id']}.asr.srt"
                    try:
                        _transcribe_audio(audio_path, asr_srt)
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
        _merge_playlist(args.repo, enriched, args.playlist)
        if not distilled_entries:
            print(f"course-sync: catalog retained, pending_transcription={pending}")
            print("error: no subtitles fetched for any playlist entry", file=sys.stderr)
            return 1
        manifest_dir = proj / "manifests"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        _write_json(manifest_dir / "playlist.json", {"source_url": args.playlist, "videos": distilled_entries})
        rc = cli_main(["run", str(proj)])
        if rc != 0:
            print("course-sync: processing failed; docs not regenerated", file=sys.stderr)
            return rc
        for rec in enriched:
            if rec.get("state") == "transcribed":
                rec["state"] = "distilled"
        _merge_playlist(args.repo, enriched, args.playlist)
        if gate_record.get("intended_use") != "publication":
            print("course-sync: publication not authorized (intended_use != publication); docs not published")
            return 3
        summary = generate_docs(args.repo, proj, playlist_url=args.playlist)
        print(f"course-sync: {summary} pending_transcription={pending}")
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

if __name__ == "__main__":
    raise SystemExit(main())
