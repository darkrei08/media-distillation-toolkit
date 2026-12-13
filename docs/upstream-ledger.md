# Upstream ledger and benchmarks (MD-ASR-02, MD-VIS-01, MD-OCR-01, MD-PERF-01)

Inspected 2026-12-13 via GitHub API (latest default-branch commit per repo).
No Rizzo (`Rizzo-AI-Academy/rizzo-flow`) or `fast-jev-compaction` integration
exists in this project; both are excluded by operator directive.

| Repository | License | Latest commit | Verdict |
| --- | --- | --- | --- |
| SYSTRAN/faster-whisper | MIT | `6cb639e70786aea42b9233006ae60eaf07190bdb` | ADOPT: shipped adapter script, benchmarked below |
| kajisho5/ffmpeg-skill | MIT | `041d3f3a8ef97c76a248ea68db72eff2271f3cf9` | ADAPT: patterns only (timestamp frames, tile contact sheets); no code/deps copied, its `_common` runtime and editing features are out of scope |
| EL4CTEO/fast-anything | Apache-2.0 | `77167b987b3c7a76488c108a3254a2ec99c476f5` | REFERENCE: optional dev profiling only; not installed, not a production dependency |
| firecrawl/firecrawl | AGPL-3.0 | `30db9e2b2fd558aac4788a866dd5cf02d53b181c` | REUSE existing Data Research Stack service read-only; no duplicate deployment, no code vendored |
| dgr8akki/nano-ffmpeg | MIT | `8c7f7d3785f231414bee72db40b0f461b480b44a` | REFERENCE: CLI usability ideas only; not a dependency |
| EbookFoundation/free-programming-books | CC-BY-4.0 | `56ee57ccc9fcf59b37f462001ef3243a78610378` | REFERENCE: discovery catalog only, never blanket reproduction rights |
| FFmpeg/FFmpeg | NOASSERTION (mixed GPL/LGPL) | `e061d2c014da9bb10af4b13179a78c940ec5a70c` | ADOPT: system `ffmpeg`/`ffprobe` binaries (local 7.1.6) |
| Breakthrough/PySceneDetect | BSD-3-Clause | `30337dd07c3ae399def2d685e3bff3c5c26518b8` | DEFER: ffmpeg `scene` filter covers v1; revisit if screen-change sensitivity is insufficient |
| PaddlePaddle/PaddleOCR | Apache-2.0 | `5cf92330404ea5860077b488557bdce2268e980e` | BENCHMARK PENDING: not installed on this host |
| RapidAI/RapidOCR | Apache-2.0 | `0eef63ec6f4c73b61d94779a18aa9c164971bc4c` | BENCHMARK PENDING: not installed on this host |
| tesseract-ocr/tesseract | Apache-2.0 | `18ec4f3f241ac642625029d6120f12bf2e254ac9` | ADOPT: local 5.5.0, generic adapter in `media_distill/ocr.py` |
| ggml-org/whisper.cpp | MIT | `c331e9ca30b539cb5104150cabd654b6d6cd011c` | DEFER: no local binary; CPU-quantized candidate for later benchmark |
| m-bain/whisperX | BSD-2-Clause | `8d8e43bf3698dd1df4b011c0f1a8dd1d468ae365` | DEFER: only when word alignment/diarization is required |
| opencv/opencv | Apache-2.0 | `6d24c76749657d234964e39dd9a0bee852177e31` | DEFER: no dependency added; stdlib + ffmpeg suffice for v1 |
| JohannesBuchner/imagehash | BSD-2-Clause | `6e8e7f3d31b973463e74e0b3b33ce1f7ceded5cb` | REJECT for now: stdlib 64-bit average hash implemented in `visual_evidence.py` |

## ASR benchmark (MD-ASR-02)

Fixture: authorized local operator download (Italian Laravel course video,
creator `.it.srt` as reference), 45 s window starting at 8.080 s, 16 kHz mono
wav extracted with ffmpeg. Reference rebuilt by block-parsing the rolling
auto-captions and de-duplicating consecutive repeated lines (126 words).
Adapter: `scripts/faster_whisper_adapter.py`, CPU int8, VAD on, language `it`.

| Model | WER | CER | Hyp. words | Elapsed | RTF | Peak RSS (child) |
| --- | --- | --- | --- | --- | --- | --- |
| `small` int8 | 0.1783 | 0.1327 | 117 | 30.67 s | 0.681 | 668484 KiB |
| `base` int8 | 0.3178 | 0.1833 | 111 | 7.95 s | 0.177 | 668484 KiB |

Default for CI fallback stays `small` (`COURSE_ASR_MODEL`). Technical-term accuracy on the 8 window terms (jwt, bearer, token, login,
server, autenticazione, sicurezza, loggato): `small` 4/8 and `base` 4/8 —
both mishear "JWT Bearer" (e.g. "GVT Beerer"), so global WER understates
terminology risk on code-heavy speech. Batched row 2026-12-13 (same 45 s fixture, base int8, crude rolling-caption
reference so WER is not wave-2-comparable): standard 3248 ms WER 0.788,
BatchedInferencePipeline batch_size=8 2531 ms WER 0.786 (~22% faster, WER
unchanged). NOT RUN: GPU FP16/INT8 (no GPU device on operator host:
`/dev/nvidia*` absent, `nvidia-smi` not found, verified 2026-12-13),
whisper.cpp quantized (binary not installed), WhisperX (torch-heavy,
alignment gain unjustified against measured WER). Dependency
gotcha measured: `faster-whisper 1.2.1` calls `av.open(..., metadata_errors=...)`,
removed in PyAV 19; the CI workflow pins `av==16.0.1` (verified working here).

## OCR benchmark (MD-OCR-01)

Engine: tesseract 5.5.0 via `media_distill/ocr.py` (raw stdout preserved).

| Fixture | Time | CER | Notes |
| --- | --- | --- | --- |
| Synthetic 1280x240 code-like line (`DATABASE_URL=postgres://...`) | 0.26 s | 0.02 | One inserted space (`DATABASE _URL`); punctuation otherwise exact |
| Real video frame at 60 s (talking-head, little on-screen text) | 0.45 s | n/a (no ground truth) | 36 raw chars of noise: OCR needs screen-content frames, contact sheets are navigation only |

MD-OCR-01 benchmark 2026-12-13 (`scripts/ocr_benchmark.py`, synthetic
drawtext fixtures ide-dark/terminal/docs-light, CER after whitespace
normalization, operator host):

| Fixture | Tesseract 5 CER / ms | RapidOCR CER / ms |
| --- | --- | --- |
| ide-dark | 0.000 / 211-270 | 0.000 / 1418 |
| terminal | 0.025 / 243-302 | 0.150 / 1843 |
| docs-light | 0.000 / 258-263 | 0.000 / 2046 |

Verdict: Tesseract stays primary (best CER, ~7x faster). RapidOCR row
measured in an isolated venv (rapidocr-onnxruntime), not a repo dependency.
NOT RUN: PaddleOCR (paddlepaddle wheel disproportionate for this benchmark),
real IDE screenshot fixtures (none authorized/committed yet).

## Visual pipeline (MD-VIS-01..04)

`media_distill/visual_evidence.py`: ffprobe metadata, timestamped frame
extraction (integer ms), tile contact sheet, ffmpeg scene-score timestamps,
stdlib average-hash deduplication, unified `evidence_record` (creator/course/
video ids, ms window, sha256, config fingerprint, verification status).
Scene detection verified on a synthetic 3-segment concat video (2 cuts).
MD-VIS-03/#39 (2026-12-13): intra-scene screen changes via fixed-interval
sampling + consecutive aHash divergence (`detect_screen_changes`), excluding
timestamps within one interval of ffmpeg scene cuts. Benchmark on synthetic
gradual-slide fixture (320x180, box slides over ~3 s): scene cuts = [] (miss),
screen detector finds the slide window; no new dependency (PySceneDetect/OpenCV
stay DEFER).

## Performance and canary (MD-PERF-01, MD-CANARY-01)

Authorized local canary on the operator host (tmp project, real `.it.srt` of
the fixture video, nothing committed):

| Run | Result | Time |
| --- | --- | --- |
| `media-distill run` (452 segments) | rc 0, notes.md written (20697 bytes) | 0.166 s |
| `media-distill run` again (cache skip) | rc 0, skipped | 0.004 s |

NOT VERIFIED: live CI ingestion (YouTube bot-wall from GitHub IPs, see rights
docs), GPU paths, full-catalog timings.

MD-PERF-01 profile 2026-12-13 (cProfile over `cli run` cold distill of the
real 2722-segment lesson-01 SRT, operator host; cProfile inflates per-call
costs, treat as shape not absolute):

| Stage | Cumulative |
| --- | --- |
| Cold `run` wall (under profiler) | 1058 ms |
| nt1_lite (8183 calls, citation hashing path) | 532 ms |
| build_citation (2722 calls) | 508 ms |
| transcript_timed_hash | 249 ms |
| SRT parse | 229 ms |
| Cache-skip rerun (no profiler) | 3 ms |

Dominant in-process cost is per-segment citation hashing; ASR/ffmpeg run as
subprocesses outside this profile. Fast-Anything (EL4CTEO/fast-anything)
stays NOT RUN: ledger classifies it dev-only REFERENCE, and the measured
profile shows no bottleneck that would justify installing it.

## MD-08..15 completion (2026-12-13)

contracts.stage_staleness (per-stage staleness with forward propagation,
wired into course_sync catalog records as `stale_stages`); CLI hierarchy
wrappers status/plan/verify/sync/discover/index over existing
implementations; media_distill.semantic claim layer (categories +
validate_claim gate, inference flagged); MD-11 code-evidence extraction
from frame OCR (kind=repository_code, distinct from spoken claims);
media_distill.indexes cross-course index (identical texts merged,
same-subject divergent texts preserved for human review) and second-brain
generated indexes; media_distill.routing fail-closed model policy
(docs/model-routing.md). All covered by tests/test_md08_15.py.
