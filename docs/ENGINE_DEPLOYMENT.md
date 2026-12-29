# Standalone engine deployment

M8 remains a local evaluation build. The repository root Dockerfile builds the HumblePawn app. Build the separate engine image from the repository root on a Docker host.

```sh
docker build -f Dockerfile.engine --target runtime-cpu -t chess-coach-engine:cpu .
docker run --rm -e ENGINE_ACCESS_PUBLIC_KEY -p 127.0.0.1:8000:8000 chess-coach-engine:cpu
```

The service runs as an unprivileged user and reads `PORT` with a default of 8000. Check `GET /v1/health` before routing requests. With no mounted artifacts, expect rules-only analysis. To enable objective and human-policy analysis, mount the verified Linux Stockfish 19 executable, model weights and optional Syzygy directory under `/app/artifacts/local` as a read-only volume. Preserve the executable bit. Startup rejects symlinks, unknown files and checksum mismatches. Run `make verify-checksums` on a native host to require the default binary and 5M checkpoint.

The optional `runtime-cuda` target requires Linux x86-64 and a compatible NVIDIA runtime. It selects the 23M checkpoint by default. Set `ENGINE_MAIA_MODEL` to `maia3-79m` for the larger checkpoint. Both image targets still require build and runtime testing.

## Identity and data

`ENGINE_AUDIT_DB_PATH` sets the audit log and result cache database. By default it is in the system temporary directory, with cached results in a `blobs` folder beside it. Use a private writable location to keep them across restarts.

Set `ENGINE_ACCESS_PUBLIC_KEY` to the trusted issuer's Ed25519 public PEM before starting the container. Keep the signing key outside the service and use a separate key for erasure. Missing or invalid verification configuration disables engine access. The container liveness probe expects an anonymous 401. For readiness, call `GET /v1/health` with a valid grant and check the capabilities.

Send one `Authorization: Bearer <JWT>` header on every request, including health, docs, OpenAPI and SSE. The issuer must sign with EdDSA and supply `iss=humblepawn`, `aud=chess-coach-engine`, `tenant_id` and `sub` (each 1–128 visible ASCII characters without spaces), integer Unix times `iat` and `exp` at most 300 seconds apart, and the exact scope `engine:use`. Benchmark runs require a separate `engine:benchmark` grant and are limited to one concurrent run per process. Erasure uses the independent grant below.

Issue grants only after establishing tenant membership and subject identity. Job status, results, cancellation, streams and exercise sessions belong to that exact pair. Streams close at grant expiry. Reconnect with a fresh grant for the same pair to replay progress. Use an HTTP client that supports bearer headers and never put grants in URLs. Job IDs and cookies alone confer no access.

The erasure endpoint requires an EdDSA bearer JWT. Set `ENGINE_ERASURE_PUBLIC_KEY` to the trusted issuer's Ed25519 public PEM. Keep the private key with the issuer. The engine expects issuer `humblepawn`, audience `chess-coach-engine`, subject matching the requested account, scope `player:erase`, a unique `jti`, and integer `iat` and `exp` no more than 300 seconds apart. The engine consumes the grant in the erasure transaction. Missing verification configuration disables erasure.

Use HTTPS and set `ENGINE_COOKIE_SECURE=true` (or `ENGINE_TRUST_PROXY_HEADERS=true` when behind a loopback TLS-terminating proxy sending `X-Forwarded-Proto: https`). Suppress request paths and authorization headers in access logs. Authenticated exercises use an HTTP-only, same-site session cookie whose 3600-second lifetime stays aligned with server expiry. The store retains up to 96 exercises per session, enforces per-client creation rate limiting (429), rejects new sessions at capacity (503) rather than evicting live sessions, and expires sessions after one hour. Keep a single worker for local testing. Session data is process-local.

The standalone player model and grant ledger use local SQLite. The app's account database and token issuer are not connected to this service. Cloud deployment needs shared durable storage and authentication integration before accepting account traffic. Paid selectors and experimental features remain disabled.
