# 0002 — Emergency consolidation and migration handoff

Date: 2026-12-16. Status: accepted.

## Context

The development server is unstable and will be replaced. Local work had to be
preserved before any further development and the `dev` branch had to be a
reproducible starting point on a new machine.

## Decision

- Preserve first: every local branch, worktree and reachable commit is on the
  authorized GitHub remote, plus recovery refs for commits that had become
  unreachable (`git fsck`), including two checkpoint commits written by a
  concurrent session.
- Integrate only verified work into `dev`: the speech-coverage audit hardening
  with the `audit-speech` CLI and the contribution-policy + YTPTube-root deploy
  commits, merged through PR #93 after `python3 -m unittest discover tests`
  (`Ran 195 tests ... OK`), byte-compile, wheel build, CLI smoke and the hosted
  `CI` / `test` job passed.
- Never merge a recovery ref that carries unfinished or runtime state; keep it
  preserved separately.
- Handoff lives in the repository: `docs/MIGRATION-HANDOFF.md` and
  `docs/RECOVERY-MANIFEST.json`.

## Consequences

- The open GGA findings stay on the map (rights gate on `watch` import, video-ID
  validation, integer rate fields in the emitted report). They are follow-ups,
  not blockers for migration.
- The emergency `prestaged/untracked/...--20261216-154500` ref published
  `data/ytptube/ytptube.db` on a public repository; this needs an operator
  decision (visibility, history purge, credential rotation) and is recorded as
  an open risk in the handoff. Do not commit runtime data again.
- `deploy/pocket-id/docker-compose.proxy.yaml` keeps host-absolute paths that
  must be adjusted on the new host; it was documented rather than changed while
  the old stack is running.
