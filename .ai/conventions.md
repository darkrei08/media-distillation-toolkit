# Conventions

Authoritative rules live in `AGENTS.md` at the repository root (branch model:
feature work from `dev`, GGA gate on every commit, stdlib-only core, thin
surgical diffs). Highlights for this project:

- The toolkit stays creator-agnostic: creator/course knowledge belongs in
  course configuration files inside creator repositories, never in Python
  constants. A second, unrelated creator must work without code changes.
- Catalog writes are lossless and atomic; failed entries keep explicit
  states (`pending_transcription`, `failed`, `blocked`) and are never
  silently dropped.
- Acquisition and publication are distinct authorizations (MD-06); WF-10
  deny-by-default is never weakened, and consent evidence is never fabricated.
- External tools (yt-dlp, whisper, ffmpeg) are invoked via subprocess only;
  no third-party Python dependencies without an approved task.
