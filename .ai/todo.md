# Todo

Wave 1 (2026-12-13) completed implementation for MD-01..MD-04 with tests;
MD-05 migration prep and MD-06/MD-07 design landed. Open, in dependency order:

- MD-05 (#19): execute `miciodev-distill` rename — operator authorization required.
- MD-06 (#20): remaining rights gaps — gate the `watch` lane, container-scope
  snapshots, mid-run expiry recheck, two-record target model.
- MD-07 (#21): implement local acquisition flow end-to-end (Pinchflat →
  TrueNAS → local workers → publication); demote CI to validation/publish.
- MD-08 (#22): full resumable stage persistence (per-stage fingerprints,
  progress.json updates from runs, stale-stage recomputation).
- MD-09 (#23): generic `media-distill` CLI hierarchy.
- MD-10..MD-18 (#24–#32): semantic distillation, code evidence, multimodal,
  cross-course index, model routing, Second Brain, benchmarks, research
  ledger upkeep, canary/release.

Full map: issue #33.


## Wave 2 (2026-12-13): upstream adoption + multimodal

- [x] MD-ASR-01 unified faster-whisper adapter contract (course_sync + CLI); openai-whisper CLI path removed; CI pins `av==16.0.1`
- [x] MD-VIS-01/02/04 visual evidence adapter (probe/frames/contact sheet/ahash dedup)
- [x] MD-OCR-02 tesseract adapter (raw preserved); MD-EVD-01 evidence_record + validate_claim
- [x] MD-UX-01 `media-distill` alias + `doctor` JSON command; MD-REF-01 research-stack records
- [x] Upstream ledger (15 repos, commits/licenses/verdicts): docs/upstream-ledger.md
- [x] Local authorized canary PASS (452 segments; rerun cache-skip 0.004s)
- [ ] MD-ASR-02 GPU/batched/whisper.cpp/WhisperX rows NOT RUN (#36)
- [ ] MD-VIS-03 within-scene screen-change detection (#39)
- [ ] MD-OCR-01 PaddleOCR/RapidOCR rows NOT RUN (#41)
- [ ] MD-PERF-01 fast-anything profiling NOT RUN (#45)
- [ ] MD-KB-01 cross-course claim validation in CI (#47)
- [ ] MD-CANARY-01 live CI canary NOT VERIFIED (YouTube bot-wall) (#48)
- [ ] Operator decisions pending: merge PR #34 + course PR #1 into dev; repo rename `miciodev-distill`; optional CI cookies lane


## Wave 3 (2026-12-13): correctness, multi-course, conditional merge

- [x] Real multi-course isolation in course_sync (catalog/ + courses/<id>/ views, lessons, progress.json); two-course integration test incl. reorder/partial/restart subprocess
- [x] Case-safe source identity (_safe_stem: lowercase passthrough, hash suffix otherwise, traversal rejected)
- [x] Attempt vs last-success state separation + full processing_fingerprint; stale flag on config/model change
- [x] Evidence contract aligned (validate_evidence == evidence_record; OCR linked to source frame; creator attribution requires source-kind evidence)
- [x] Publication safety: direct-download cron workflow deleted; CI contents:read, pinned toolkit SHA, validation+tests only
- [x] Real MicioDev migration completed (24/24/24, validator PASS, catalog/migration-report.json); remote rename NOT executed (operator-only)
- [x] Wheel smoke PASS in clean venv (media-distill doctor, python -m media_distill.asr_adapter); av==16.0.1 documented
- [x] Visual/OCR hardening (streaming hash, atomic writes, bounds, exact raw OCR) + hybrid dedup (sha256 + ahash + OCR fingerprint)
- [x] Human-edited preservation (<!-- human-edited --> marker) for notes and glossary
- [ ] Merge authorization/gates: independent review + CI on exact HEADs, then conditional merge to dev (no main promotion, no rename)


## Emergency consolidation (2026-12-16)

- [x] Preserve all local branches, worktrees and unreachable commits on origin (recovery refs `prestaged/recovery/*-20261216-151321`)
- [x] Integrate verified work into `dev` via PR #93: speech-coverage audit hardening + `audit-speech` CLI (#69/#78), contribution policy and YTPTube-root deploy fix
- [x] Handoff docs: `docs/MIGRATION-HANDOFF.md`, `docs/RECOVERY-MANIFEST.json`
- [x] Fresh clone of `origin/dev` reproduces the suite: `Ran 195 tests ... OK`
- [ ] Operator decision: emergency ref `prestaged/untracked/...--20261216-154500` published `data/ytptube/ytptube.db` on a public repo (visibility, history purge, credential rotation)
- [ ] Adjust host-absolute paths in `deploy/pocket-id/docker-compose.proxy.yaml` on the new server
- [ ] Follow-ups kept open on the map: rights-gate check on `watch` import, video-ID validation, integer rate fields in the emitted report
