# media-distillation-toolkit

Reusable Python toolkit that turns lawfully downloaded course media into
verifiable transcripts and distilled knowledge notes. It is the shared
engine for the content repositories below; it contains no course content.

Content repositories:

- `darkrei08/miciodev-distill` — MicioDev courses only (Laravel 13 + Vue 3).
- `darkrei08/fiscosemplice-distill` — Fisco Semplice only (affitti brevi, 2026 scope).

## Capabilities (verified)

- ASR adapters: faster-whisper and whisper.cpp (Vulkan GPU on the operator
  host), one shared transcript format with real segment start/end times.
- Speech-coverage verifier (`media_distill/speech_coverage.py`): measures
  the union of real transcript intervals against independently detected
  speech (ffmpeg silencedetect), reports uncovered gaps and low-word-
  density windows. Last-timestamp reach is never treated as completeness.
- Claim/evidence generation and validation, catalog sync, staleness and
  routing indexes.

## Quick start

```bash
pip install -e .
python -m unittest discover tests   # 7 speech-coverage tests + suite
```

## Evidence boundaries

- Coverage is an estimate: silencedetect can count loud music as speech
  and miss quiet speech. Reports keep gap lists visible.
- Segment ends in older repo transcripts were estimated from the next
  start timestamp (capped); new runs must store real backend ends.

## Documentation

See `docs/` for upstream adapter research and the ASR benchmark.
