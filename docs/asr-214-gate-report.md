# STAB-12 #214 — ASR measured promotion gate (WER/RSS/RTF)

Date: 2026-12-12. Host: this workstation (see hardware note below).
Supersedes the NOT MEASURED inventory in the #102 gate evidence
(`docs/asr-gate-evidence.md` on branch `feat/wf10-contract`) for the
measured criteria only; the #102 verdict logic is kept.

## Fixtures (synthetic, authorized, with reference legend)

Generated locally, never committed as media:

- TTS: Piper 1.9.1 (`pip install --target /tmp/asr214/pkg piper-tts
  faster-whisper`, both from PyPI cache/network; voices from
  huggingface.co/rhasspy/piper-voices: `it_IT-paola-medium`,
  `en_US-lessac-medium`).
- IT (6676 ms): "Il documento descrive la procedura di revisione del
  bilancio. La relazione tecnica resta archiviata nella cartella
  condivisa."
- EN (6107 ms): "The document describes the budget review procedure.
  The technical report remains archived in the shared folder."
- Normalized to 16 kHz mono s16le with ffmpeg 7.1.6 (quickstart shape).
  Reference text = the TTS input, so WER is measured against a known
  legend. ffmpeg `av` decode path in faster-whisper 1.2.1 hit an
  `av.open(metadata_errors=...)` incompatibility; audio was fed as a
  numpy float32 array from the WAV instead (same samples).

## Measurement (exact commands)

```sh
python3 -m pip install --target /tmp/asr214/pkg piper-tts faster-whisper
# Piper synth per docs/quickstart-asr.md shape, faster-whisper base/small
# int8 CPU, word_timestamps=True, language forced it/en.
```

| Model | Lang | WER | Audio ms | Transcribe ms | RTF | Peak RSS (cum. max) | Words w/ ts |
|---|---|---|---|---|---|---|---|
| faster-whisper base int8 CPU | it | 0.0 | 6676 | 1390 | 0.208 | 337 MB | 100% (17) |
| faster-whisper base int8 CPU | en | 0.0 | 6107 | 1090 | 0.179 | 490 MB | 100% (16) |
| faster-whisper small int8 CPU | it | 0.0 | 6676 | 3400 | 0.509 | 776 MB | 100% (17) |
| faster-whisper small int8 CPU | en | 0.0 | 6107 | 3040 | 0.498 | 793 MB | 100% (16) |

Hardware class: this workstation CPU (no CUDA used), 38 GB RAM,
Python 3.13.5, ffmpeg 7.1.6-0+deb13u1. RSS is `ru_maxrss` cumulative
process peak (upper bound, includes model load); per-model processes
would isolate it further. Model pull: HF hub unauthenticated, cached
under /tmp/asr214/hf only; nothing added to project dependencies.

## Gate evaluation (WF-10 section 3 thresholds, #214 acceptance)

| Criterion | Threshold | Measured | Verdict |
|---|---|---|---|
| Italian WER (synthetic) | <= 0.15 | 0.0 (base and small) | PASS on this fixture class |
| English WER (synthetic) | recorded | 0.0 | PASS |
| Peak RSS Profile A envelope | <= 2.0 GB | <= 0.80 GB cum. max | PASS |
| Real-time factor | recorded | base 0.18-0.21, small ~0.50 | RECORDED |
| Word timestamps | >= 99% | 100% both | PASS |

## Promotion decision

**Keep provisional; do NOT promote a permanent default from this
evidence.** Numbers justify continuing with the provisional
whisper-family default (faster-whisper measured here stands in for
the whisper.cpp lane only as a CPU-feasibility signal — whisper.cpp
itself was NOT RUN, no binary exists on this host), and they do not
justify upgrading base->small: identical WER, ~2.4x RTF, ~1.6x RSS.
Clean TTS speech is the easiest possible fixture class; real Italian
long-form (accents, overlap, noise, code-switching) remains
unmeasured. No permanent ASR infrastructure is justified yet, per
#214. Existing authorized captions stay preferred; ASR remains the
fallback when captions are absent (quickstart rule unchanged).

## NOT RUN

- whisper.cpp binary/checkpoint: NOT RUN (absent on host).
- Parakeet/WhisperX/FunASR/Qwen/MOSS candidates: NOT RUN (docs/asr-backends.md shortlist unchanged).
- Real-speech or noisy/accented Italian fixtures: NOT RUN.
- CJ-1 schema validation on measured output: NOT RUN here (unit path in tests/test_wf10_contract.py on the wf10 branch).
- Media publishing flow into Second Brain: NOT RUN (no authorized media used).

All installs/models/fixtures live under /tmp/asr214 and are removed
after this report; the toolkit stays dependency-free.
