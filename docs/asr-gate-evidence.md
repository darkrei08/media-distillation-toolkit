# ASR gate evidence (WF-10 section 3 / WF-16 gate)

Honest attempt log, this host, stdlib-only environment. Nothing below
claims a measurement that was not made.

## Inventory (exact commands and results)

| Check | Command | Result |
| --- | --- | --- |
| ffmpeg | `ffmpeg -version` | present: `ffmpeg version 7.1.6-0+deb13u1` |
| whisper binaries | `command -v whisper whisper-cli whisper.cpp main` | all absent |
| TTS routes | `command -v espeak espeak-ng piper piper-tts flite festival say` | all absent; no Italian TTS route in env |
| faster-whisper module | `python3 -c "import importlib.util; ...find_spec('faster_whisper')"` | `None` (not installed in the project env; `dependencies = []`) |
| pip install attempt (bounded) | `python3 -m pip install --target /tmp/wf10-asr/pkg faster-whisper` | succeeded in well under 10 min: `Successfully installed ... faster-whisper-1.2.1 ...` (404 MB incl. deps) into `/tmp`; **deleted after the attempt** (`rm -rf /tmp/wf10-asr`), never added to project deps |
| Model download | not attempted | a `base` download (~140 MB) would only have transcribed a tone (below); not spent |
| Synthetic non-speech fixture | `ffmpeg -f lavfi -i sine=frequency=440:duration=2 -ar 16000 tone.wav` | generated (63 KB WAV, exit 0); a sine tone is **not speech** |

## Why WER is NOT MEASURED

The gate requires synthetic *Italian speech*. No TTS (espeak/piper/flite/…)
exists in this environment, and no whisper binary or model is installed.
Transcribing a 440 Hz tone would produce hallucinated text, not a WER.
Recording that honestly is the outcome; fabricating a number is not.

## Threshold table (WF-10 section 3 adoption gate)

| Criterion | Threshold | Status |
| --- | --- | --- |
| Italian WER on synthetic set | <= 0.15 | **NOT MEASURED** (no Italian speech fixture possible without TTS) |
| Peak RSS, Profile A envelope | <= 2.0 GB | **NOT MEASURED** |
| Real-time factor | recorded baseline on first run | **NOT MEASURED** |
| Word timestamps present | >= 99% of words | **NOT MEASURED** |
| Schema-valid CJ-1 output | 100% of windows | **NOT MEASURED** for a real ASR runner; the CJ-1/stub path is unit-tested (`tests/test_wf10_contract.py`) |

## Verdict

**ASR default NOT PROMOTED.** The provisional default (whisper.cpp with a
pinned large-v3-turbo checkpoint, quantized, CPU, serialized 60 s windows)
stays provisional until WF-16 measures the gate above on synthetic Italian
speech with a pinned checkpoint. faster-whisper remains non-fallback
(stale release train, 2025-10-31) per the spec; its installability here
does not change that verdict.

## Injectable interface

`media_distill.windows.Transcriber` is a `Protocol`:
`transcribe_window(unit) -> list[CJ-1 records]`. The pipeline
(windows -> checkpoints -> citations) runs end-to-end against a stub
transcriber in tests, so the contract is exercised without any ASR engine.
