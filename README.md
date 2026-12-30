# HumblePawn corresponding source

This repository contains the HumblePawn browser client, website backend and chess analysis engine. The source matches HumblePawn development commit `31f7c9a`, which can be newer than the running website. Earlier releases stay available in the commit history, including the [previous published source](https://github.com/keegang22/humblepawn-open-source/tree/d69f372). The social share image is served by the website. Account data, credentials, deployment settings, the test suite and engine binaries are not included.

## Engine and backend

The analysis engine in `src/chess_coach/` and the website backend in `backend/app/` are distributed under [AGPL version 3](AGPL-3.0.txt), with their settings, schemas, benchmarks, build files and scripts. Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components keep their own licenses. See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

- Build the website with `docker build .`. It needs a PostgreSQL `DATABASE_URL`, `JWT_SECRET_KEY` and `BYOK_ENCRYPTION_KEYS` at run time.
- Build the engine service with `docker build -f Dockerfile.engine --target runtime-cpu .`. See [ENGINE_DEPLOYMENT.md](docs/ENGINE_DEPLOYMENT.md).
- `artifacts/lock.json` pins every downloaded engine file by SHA-256.

## Browser release

The combined browser client in `frontend/` is distributed under [GPL version 3](GPL-3.0.txt). Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components retain their own notices and licenses. This grant does not cover trademarks.

From `frontend/`, run `npm ci` and `npm run build`. The build was verified with Node 26.15.1 and npm 11.21.3. Run `npm run test:engines` for the browser engine unit tests. The client expects the HumblePawn HTTP API at the same origin. Dependency terms are in [NOTICES.md](NOTICES.md) and the [Tailwind CSS license](frontend/public/TAILWINDCSS-LICENSE.txt). The [earlier Chessground browser release](https://github.com/keegang22/humblepawn-open-source/tree/341130002b8a5a1089f774616dc22c87bc61a1f1) remains available.

## Engine releases

* [Stockfish.js 19.0.2 source and build scripts](https://github.com/nmrugg/stockfish.js/tree/v19.0.2) by Nathan Rugg, the Stockfish developers and contributors, GPL version 3. The three single, lite single and multithreaded builds come from the unmodified `stockfish@19.0.2` npm package. Use `npm pack stockfish@19.0.2` and compare the extracted JS and WASM with the manifest hashes.
