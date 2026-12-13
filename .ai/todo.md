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
