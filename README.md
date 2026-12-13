# Media Distillation Toolkit

A dependency-free Python 3.11+ foundation for validating source manifests and turning available transcript JSON into deterministic Markdown. Automatic channel archiving is delegated to one Pinchflat-NGX instance. The toolkit does not bundle a downloader or an ASR model.

## Architecture

![Architecture of the media distillation toolkit: the operator runs the CLI entrypoint, the argument parser dispatches to the JSON loader, which feeds either the manifest validator or the transcript renderer, and the renderer writes Markdown to an output file](docs/archify/media-distillation-toolkit.svg)

The whole runtime is one CLI with two commands. `validate` reads a manifest JSON, checks it with `validate_manifest()` and reports errors or exit code 0; `render` reads transcript JSON, turns it into Markdown with `render_transcript()` and writes it to `--output`. Both helpers are pure standard-library functions, so the package needs no third-party dependency.

## Prerequisites

- Python 3.11 or newer.
- Git, if you are working from a checkout.
- Optional Docker Compose and a Pinchflat-NGX deployment for acquisition.
- Optional local ASR workflows may need `ffmpeg`, a GPU runtime, and their own isolated environment.

## Quickstart from a checkout

```sh
python3 -m media_distill validate examples/playlist-manifest.json
python3 -m media_distill render examples/transcript.json --output artifacts/transcript.md
```

Create the ignored output directory first when needed:

```sh
mkdir -p artifacts
```

On PowerShell:

```powershell
New-Item -ItemType Directory -Force artifacts | Out-Null
py -m media_distill validate examples/playlist-manifest.json
py -m media_distill render examples/transcript.json --output artifacts/transcript.md
```

## Optional editable install

The runtime has no third-party dependencies. An editable install adds the `micio-distill` console command.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
micio-distill validate examples/playlist-manifest.json
micio-distill render examples/transcript.json --output artifacts/transcript.md
```

## Check the toolkit

```sh
python3 -m unittest discover -s tests -v
python3 -m media_distill validate examples/playlist-manifest.json
mkdir -p artifacts
python3 -m media_distill render examples/transcript.json --output artifacts/transcript.md
```

## Pinchflat-NGX acquisition on TrueNAS

Pinchflat-NGX is the single acquisition owner for automatic channel, playlist, and video archiving. Its GUI remains the place to configure media profiles, cookies, subscriptions, and source policies. The toolkit only calls the documented management API and reconciles the resulting files.

The deployment keeps control-plane state separate from the media corpus:

- `/config` contains Pinchflat settings and database state.
- `/downloads` is an operator-provided TrueNAS/ZFS filesystem mount and is the human-browsable media library.
- `/staging` is an operator-provided local filesystem used for temporary downloads before transfer to the NAS.

Set absolute host paths and credentials in the shell or an ignored Compose `.env` file. Never commit them:

```sh
export PINCHFLAT_CONFIG_DIR=/var/lib/pinchflat-ngx
export TRUENAS_MEDIA_ROOT=/mnt/truenas/media
export PINCHFLAT_STAGING_DIR=/var/tmp/pinchflat-ngx-staging
export PINCHFLAT_USERNAME=operator
export PINCHFLAT_PASSWORD='replace-me'
export PINCHFLAT_MEDIA_PROFILE_ID=1

mkdir -p "$PINCHFLAT_CONFIG_DIR" "$PINCHFLAT_STAGING_DIR" "$TRUENAS_MEDIA_ROOT"
docker compose -f deploy/compose.yaml config --services
docker compose -f deploy/compose.yaml up -d
```

Open <http://127.0.0.1:8945/> after the container is healthy. The port is loopback-only and Basic Auth is enabled. The image is pinned to release `2026.11.2` and its multi-platform digest.

Enqueue sources from the toolkit or use the Pinchflat GUI. The rights
gate applies to both routes: validate the WF-10 gate record before
enqueueing anywhere (GUI included). CLI enqueue and retry enforce it
and deny by default:

```sh
micio-distill gate path/to/gate.json
micio-distill enqueue --gate path/to/gate.json \
  'https://www.youtube.com/@channel' \
  'https://www.youtube.com/playlist?list=PLAYLIST_ID'
```

Reconcile Pinchflat's state with a manifest and verify that every reported artifact exists below the TrueNAS media root:

```sh
micio-distill reconcile examples/playlist-manifest.json \
  --media-root "$TRUENAS_MEDIA_ROOT" \
  --output artifacts/playlist-manifest.reconciled.json
```

A failed item remains in the manifest as `stale` with `queue_error`; it can be retried through Pinchflat's GUI or the API-backed command:

```sh
micio-distill retry MEDIA_ID --gate path/to/gate.json
```

The client uses these environment variables:

| Variable | Purpose |
|---|---|
| `PINCHFLAT_URL` | Pinchflat base URL, default `http://127.0.0.1:8945` |
| `PINCHFLAT_USERNAME` / `PINCHFLAT_PASSWORD` | Basic Auth credentials |
| `PINCHFLAT_MEDIA_PROFILE_ID` | Profile used when creating sources |
| `TRUENAS_MEDIA_ROOT` | Default TrueNAS host media root for `reconcile`; canonical name used by Compose |
| `PINCHFLAT_MEDIA_ROOT` | Backward-compatible default host media root for `reconcile` |

The API surface is intentionally narrow: create a source with `POST /sources`, read media with `GET /api/media`, inspect one item with `GET /api/media/:id`, and force a retry with `POST /api/media/:id/actions/download`. Pinchflat remains the owner of download status and file paths. The manifest remains the owner of corpus membership, transcript provenance, checksums, and retention decisions.

See [`docs/pinchflat-fetch-lane.md`](docs/pinchflat-fetch-lane.md) for the ownership and reconciliation contract.

## Pocket ID SSO (OIDC) and PostgreSQL

Pinchflat-NGX login uses Pocket ID (OIDC, passkey) instead of local
accounts. Pocket ID currently stores its state in PostgreSQL
(`pocket-db` service, `pocketid` database) behind a Caddy TLS proxy
for container-side discovery; Pinchflat was migrated from SQLite to
the PostgreSQL image build (`2026.11.2-postgres`) with the in-app
`/postgres_migration` transfer, keeping the SQLite config as a
timestamped backup under the ignored runtime directory. LAN entry is
`http://192.168.87.15:8946`; Pocket ID itself is reached over HTTPS
at `https://herdr.tail624b7.ts.net:8948`. Setup, required env keys,
certificate renewal, and rollback are documented in
[deploy/pocket-id/README.md](deploy/pocket-id/README.md).

## Input formats and transcription boundary

A manifest is an object with a valid HTTP(S) `source_url` and a non-empty `videos` array. Each video requires a unique `id`, a non-empty `title`, and a valid HTTP(S) `url`. A transcript is either a segment array or an object containing `segments`; each segment requires `text` and may contain `timestamp` or `start`, plus `speaker`.

Pinchflat subtitles are preferred over ASR. The `subtitles` subcommand converts WebVTT or SRT files into transcript JSON:

```sh
micio-distill subtitles "$TRUENAS_MEDIA_ROOT/Shows/video.it.vtt" --output artifacts/video.json
micio-distill render artifacts/video.json --output artifacts/video.md
```

If platform subtitles are absent, run the optional external local-ASR adapter explicitly. This example uses the repository's faster-whisper adapter in a separate runtime environment:

```sh
micio-distill transcribe audio/video-id-16k-mono.wav \
  --output artifacts/video-id.json \
  --adapter-command .venv-faster-whisper/bin/python \
  scripts/faster_whisper_adapter.py --model large-v3 --language it
micio-distill render artifacts/video-id.json --output artifacts/video-id.md
```

The adapter command receives `--input PATH --output PATH` and must write a JSON object with timestamped `segments` (`start`, `text`, and optional `end`, `speaker`, or `language`). The host validates the result and replaces the output atomically; failed, missing, or malformed adapter runs leave an existing output unchanged. It never calls Pinchflat or changes manifest record states, so platform subtitles remain the first route and Pinchflat remains the acquisition owner. The toolkit never silently falls back to a remote model. See [`docs/quickstart-asr.md`](docs/quickstart-asr.md) and [`docs/asr-backends.md`](docs/asr-backends.md).

## Development

Tests use only the Python standard library:

```sh
python3 -m unittest discover -s tests -v
```
