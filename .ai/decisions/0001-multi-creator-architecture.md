# 0001 — Multi-creator, multi-course architecture

Date: 2026-12-13. Map: issue #33. Tickets: #15–#32.

## Decision

1. Generic versioned contracts (`media_distill/contracts.py`, MD-02) define
   Creator/Course/Source/Membership/Lesson/Artifact/State/Evidence/Claim/
   Eligibility on stable platform IDs, kept separate from playlist order.
2. The toolkit is creator-agnostic (MD-03): all MicioDev/Laravel/Vue knowledge
   moved to `courses/laravel-13-vue-3/course.json` in the creator repository.
3. Catalog integrity is lossless (MD-04): partial acquisition retains every
   discovered entry with explicit state; docs regenerate only after a
   successful processing run; ASR vs downloaded-caption provenance is stored
   per entry; lesson filenames are stable video IDs.
4. Acquisition ownership moves local (MD-07): Pinchflat/TrueNAS acquisition,
   local processing, GitHub Actions demoted to validation and publication.
   Direct yt-dlp from GitHub runners is bot-walled (verified run 49094116027)
   and the cookies-secret workaround is interim only.
5. The creator repository rename to `miciodev-distill` is prepared
   non-destructively (MD-05) and executes only with operator authorization.

## Consequences

- `course_sync` requires `--playlist` or `playlist_url` in course config.
- Adding a creator/course is configuration, not code.
- MD-06 separation is partial: `course_sync` publication gate and `cli
  enqueue` acquisition gate landed; `watch` lane gating and container-scope
  snapshots remain open.
