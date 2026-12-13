# Local acquisition architecture (MD-07)

Preferred architecture; the GitHub-hosted direct-download lane is retained
only as a deprecated interim path.

```text
Authorized sources
  -> Pinchflat/local acquisition (operator host / TrueNAS, residential IP)
  -> Private TrueNAS media storage (loopback-only Pinchflat: deploy/compose.yaml)
  -> Local processing workers (toolkit transcribe/distill on authorized artifacts)
  -> Evidence validation (hashes, provenance, reviewer status)
  -> Approved knowledge publication (separate publication authorization)
  -> GitHub creator repositories (derived notes only)
```

## Why not direct downloads in GitHub Actions

Verified 2026-12-13 (CI run 49094116027, and follow-up 49094116027-series
runs): YouTube bot-walls GitHub Actions egress IPs for yt-dlp on every
player client ("Sign in to confirm you're not a bot"). Alternate-client
retries do not beat it. The interim workaround is an operator-exported
`YOUTUBE_COOKIES` secret, which puts a personal browser session credential
into public-repository CI — explicitly not the target architecture. Do not
evade platform access controls; classify acquisition blocks explicitly
(catalog states: `blocked`, `pending_transcription`, `failed`) instead of
retrying futilely every schedule tick.

## Division of labor

- Pinchflat owns acquisition state on the operator's infrastructure
  (downloads, errors, paths) — see `docs/pinchflat-fetch-lane.md`.
- The toolkit owns manifests, provenance, processing states and evidence
  validation. It never needs YouTube session cookies when artifacts arrive
  through the authorized local lane.
- GitHub Actions in creator repositories should run: schema validation
  (`media_distill/contracts.py`), deterministic fixture tests, unit and
  integration tests, publication-eligibility checks, and repository
  integrity checks. Raw media, captions, transcripts, credentials and
  private evidence never enter public repositories (`NOTICE.md` boundary).
- Publication is a separate authorization from acquisition
  (`docs/rights-separation.md`).

The existing `distill-course.yml` workflow remains in place until the
local lane produces artifacts routinely; when it does, demote the workflow
to validation/publish-only and remove the cookies secret.
