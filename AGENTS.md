# AGENTS.md

> Entry point for any AI coding agent working in this repository.

The contribution policy, validation gate and pull request expectations live in
[CONTRIBUTING.md](CONTRIBUTING.md). Read it before changing anything here.

## Code review rules (GGA)

- Python 3.11+ standard library only; `pyproject.toml` dependencies stay empty
  unless a task explicitly approves a new dependency with licence notes.
- Deterministic output: sorted keys, integer milliseconds (never float
  seconds), LF-joined canonical JSON where hashes are computed over records.
- Never print, log, or commit secrets, credentials, or tokens. Full host
  paths (directory components) must not be embedded in metadata fields of
  emitted records or manifests (source basenames are required identity
  fields); paths the operator passes on their own terminal may be echoed
  by the CLI. Primary content payloads (transcript text, frame OCR text)
  are the data being processed, not metadata leakage - handle them under
  the boundary rules above.
- Acquisition rights: no download/enqueue without a valid rights-gate record
  (see `media_distill/rights_gate.py`); deny by default.
- Tests use `unittest` and must pass with `python3 -m unittest discover tests`
  from the repository root; synthetic fixtures only, no network in tests.
- Keep the toolkit's existing module APIs stable; add new modules for new
  contract surfaces instead of rewriting working lanes in place.
- Do not commit media artifacts, model weights or downloaded samples.

## Repository memory

Before planning or editing, check this file and the implementing issue.
After a change, record what changed and why in the commit message.
