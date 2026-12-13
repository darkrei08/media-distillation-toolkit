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
