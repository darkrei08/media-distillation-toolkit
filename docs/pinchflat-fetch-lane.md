# Pinchflat-NGX fetch lane

Pinchflat-NGX is the single acquisition engine for automatic channel archiving. Its GUI owns source configuration and queue operations; this toolkit owns the manifest and the downstream transcript boundary.

## Topology

The Compose deployment has one Pinchflat-NGX service:

- `/config` is disposable control-plane state and contains the Pinchflat database.
- `/downloads` is the operator-provided TrueNAS/ZFS filesystem mount. It is the human-browsable media library and is not stored in this repository.
- `/staging` is a separate operator-provided local filesystem for temporary downloads. Pinchflat transfers completed artifacts to `/downloads` before recording the final media path.
- port `8945` is bound to loopback only.
- Basic Auth credentials are required by the container and are sent by the toolkit as HTTP Basic Auth.
- the image is pinned to release `2026.11.2` and the multi-platform image-index digest in `deploy/compose.yaml`.

No YTPTube service or bundled `yt-dlp` path remains. The toolkit package stays dependency-free.

## API contract

The client depends only on these Pinchflat-NGX endpoints:

| Method | Path | Use |
|---|---|---|
| `POST` | `/sources` | Create a channel, playlist, or video source using a configured media profile |
| `GET` | `/api/media?limit=500` | Read media records and their download/file facts |
| `GET` | `/api/media/:id` | Inspect one media record |
| `POST` | `/api/media/:id/actions/download` | Force a retry of one failed or pending record |

The API list is deliberately bounded by Pinchflat's documented maximum of 500 items. A larger corpus needs source-scoped synchronization or a future paginated API contract; the toolkit does not pretend that an unbounded response exists.

The client reads:

- `id`, `original_url`, and `title` as identity and display facts;
- `media_filepath`, `media_size_bytes`, and `media_downloaded_at` as completed artifact facts;
- `last_error` as a failure fact;
- `subtitle_filepaths` as the platform-caption fact.

Pinchflat paths are container paths below `/downloads`. The client converts them to relative paths. Reconciliation joins those relative paths to the operator's host `--media-root`, never to a repository-local corpus directory.

## Ownership and reconciliation

Pinchflat owns:

- media item identity and download state;
- error text and download timestamps;
- output file path and reported byte size;
- platform subtitle file paths.

The toolkit manifest owns:

- corpus membership and stable manifest record identity;
- transcript path and provenance;
- checksums and retention decisions;
- human verification state.

Reconciliation is read-only against Pinchflat and never deletes files or manifest records:

| Observed state | Manifest result |
|---|---|
| Downloaded item with a matching file and size | Record artifact facts and clear stale/unverified flags |
| Downloaded item whose file is missing or has the wrong size | Keep the record, mark it `stale`, and explain the filesystem mismatch |
| Failed item | Keep the record, mark it `stale`, and preserve `queue_error` |
| Pending item | Record `queue_status: pending` without claiming completion |
| Downloaded item without a manifest record | Adopt it with `origin: adopted` after filesystem verification |
| Manifest record absent from the API result | Mark it `unverified`; do not delete it because Pinchflat history may be pruned |

The pass is idempotent. A second run with the same Pinchflat response and unchanged media root produces the same JSON bytes.

## Subtitle and local-ASR policy

Platform subtitles are the preferred transcript input. Pinchflat records their paths, and the reconciliation result records `platform_subtitles` and `subtitle_paths`. The `subtitles` command converts those files into transcript JSON.

When subtitles are absent, local ASR is the next route. Invoke `micio-distill transcribe` with an explicit external adapter command; the standard-library host validates and atomically publishes only a successful transcript. It does not install, select, or call an ASR model, and it never changes Pinchflat or manifest state. Remote models are optional and must be selected explicitly outside this package. See [`asr-backends.md`](asr-backends.md) for the current comparison and [`quickstart-asr.md`](quickstart-asr.md) for the faster-whisper adapter contract.

## Security and operations

- Never commit `.env`, Basic Auth credentials, cookies, model tokens, media, or transcripts.
- Keep `PINCHFLAT_CONFIG_DIR`, `TRUENAS_MEDIA_ROOT`, and `PINCHFLAT_STAGING_DIR` outside the repository.
- Keep the service loopback-only unless a separate, explicitly secured access layer is introduced.
- Pinchflat's GUI remains the operational interface for subscriptions, cookies, profiles, and source policy. The toolkit is not a replacement UI.
- A queue reset may remove `/config`, but it must not remove `/downloads` or the TrueNAS dataset.
