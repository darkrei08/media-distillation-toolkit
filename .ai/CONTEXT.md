# Context

Creator-agnostic media distillation toolkit (Python 3.11+, stdlib-only core;
heavy tools such as yt-dlp and the whisper CLI are external subprocesses).

Entry points:

- `media_distill/cli.py` — `micio-distill` commands (validate, run, watch,
  enqueue/retry via Pinchflat, subtitles, timed, transcribe, render, gate).
- `media_distill/course_sync.py` — playlist → docs-repository sync. Fully
  config-driven (MD-03): playlist URL, languages, ASR language, topics,
  observations, glossary and practices all come from a per-course JSON
  config; no creator-specific defaults. Lossless catalog with per-entry
  processing state and transcript provenance (MD-04), publication gated on
  `intended_use == "publication"` (MD-06).
- `media_distill/contracts.py` — generic versioned schemas (MD-02): Creator,
  Course, Source, PlaylistMembership, Lesson, Artifact, ProcessingState,
  Evidence, KnowledgeClaim, PublicationEligibility.
- `media_distill/rights_gate.py` — WF-10 deny-by-default gate.
- `media_distill/pinchflat.py` — loopback Pinchflat client (local acquisition
  lane, see `docs/local-acquisition-architecture.md`).

Storage: versioned JSON catalogs + Markdown notes in the creator repository;
no database. Tests: `python3 -m unittest discover -s tests` (offline,
synthetic fixtures; `test_course_migration.py` validates the sibling course
repository catalog when present).
