# Pocket ID SSO for Pinchflat-NGX

Pocket ID v3.0.0 is the OIDC identity provider for Pinchflat-NGX.
Pinchflat login is a normal browser redirect: Pocket ID passkey first,
then an authorization code returned to Pinchflat. No passwords are
stored in Pinchflat beyond the OIDC client secret in its ignored
runtime `.env`.

## Topology on this host

| Service | Role | Reach |
| --- | --- | --- |
| `pocket-id` | Pocket ID app (port 1411 inside) | `127.0.0.1:8948`, LAN `192.168.87.15:8948` |
| `pocket-db` | PostgreSQL 17 (`pocketid` database) | Docker network `media-distill_default` only |
| `pocket-proxy` | Caddy TLS terminator for container-side OIDC discovery | Docker network alias `herdr.tail624b7.ts.net` |

`APP_URL` is `https://herdr.tail624b7.ts.net:8948`. Browsers reach
Pocket ID through Tailscale Serve (`https://herdr.tail624b7.ts.net:8948`
HTTPS passkeys work from the iPhone and from this host). The Caddy
proxy exists because Tailscale Serve refuses connections from Docker
bridge networks: Pinchflat containers resolve the issuer name to the
proxy on the shared Docker network and terminate TLS there with the
Let's Encrypt certificate issued by `tailscale cert`.

Pinchflat entry point is the LAN URL `http://192.168.87.15:8946`.
Its OIDC callback is the LAN HTTP callback registered on the client,
allowed by Pocket ID's `ALLOW_INSECURE_CALLBACK_URLS=true`. That toggle
accepts HTTP callbacks for every client on this single-user instance;
remove it once every client uses HTTPS callbacks (planned Traefik
phase). Pocket ID also refuses to start with an IP-literal `APP_URL`
(WebAuthn RPID must be a domain), and its web UI blocks logins from
non-secure HTTP origins — the dashboard is therefore HTTPS-only in
practice even though the LAN port is published.

## Files and secrets

- `compose.yaml` — Pocket ID service, SQLite volume at `/app/data`
  (kept as rollback; Pocket ID runs as uid 65532, so the volume must
  be owned by `65532:65532` or startup fails).
- `docker-compose.postgres.yaml` — `pocket-db` service and the
  `DB_CONNECTION_STRING` wiring.
- `docker-compose.proxy.yaml` + `Caddyfile` — container-side TLS
  discovery proxy. Certificates live outside the repo in
  `/root/pocket-id-certs/`; renew with
  `tailscale cert herdr.tail624b7.ts.net` there (about 90 days) and
  recreate the proxy.
- `.env` (ignored, never commit) — variable names only:
  `ENCRYPTION_KEY`, `POCKET_DB_PASSWORD`, `DB_CONNECTION_STRING`.

## Run

```sh
docker compose -p pocket-id \
  -f deploy/pocket-id/compose.yaml \
  -f deploy/pocket-id/docker-compose.proxy.yaml \
  -f deploy/pocket-id/docker-compose.postgres.yaml up -d
```

## OIDC client

One confidential client (`pinchflat-ngx`, RS256, PKCE required,
consent skipped for this single-user install) with callbacks:

- `http://192.168.87.15:8946/auth/oidc/callback` (LAN entry, primary)
- `https://herdr.tail624b7.ts.net:8945/auth/oidc/callback`
- `http://100.95.65.95:8946/auth/oidc/callback`

If the UI/API is unavailable, the client can be inserted directly:
secret stored only as lowercase hex SHA-256 in the `credentials` JSON,
`callback_urls` as a JSON array, PostgreSQL timestamps as native
`timestamptz`. The matching plaintext secret lives only in Pinchflat's
ignored runtime `.env` (`OIDC_CLIENT_SECRET`).

## Rollback to SQLite

Stop the stack, remove `DB_CONNECTION_STRING` from `.env` (or drop
`docker-compose.postgres.yaml` from the `-f` list), and start Pocket
ID again. It reopens the SQLite volume at `/app/data` with the
pre-PostgreSQL users and clients. Never run both providers against
the same instance at once.
