# HumblePawn corresponding source

This repository contains the HumblePawn browser client, website backend, chess analysis engine and Maia-3 conversion tools. The source matches HumblePawn development commit `66b7f8c`, which can be newer than the running website. The [previous published source](https://github.com/keegang22/humblepawn-open-source/tree/5093b0f) preserves the earlier browser release. The social share image is served by the website. Account data, credentials, deployment settings, the test suite and model binaries are not included.

## Engine and backend

The analysis engine in `src/chess_coach/` and the website backend in `backend/app/` are distributed under [AGPL version 3](AGPL-3.0.txt), with their settings, schemas, benchmarks, build files and scripts. Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components keep their own licenses. See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

- Build the website with `docker build .`. It needs a PostgreSQL `DATABASE_URL`, `JWT_SECRET_KEY` and `BYOK_ENCRYPTION_KEYS` at run time.
- Build the engine service with `docker build -f Dockerfile.engine --target runtime-cpu .`. See [ENGINE_DEPLOYMENT.md](docs/ENGINE_DEPLOYMENT.md).
- `artifacts/lock.json` pins every downloaded engine and model file by SHA-256. Maia-3 checkpoints come from CSSLab and are not redistributed here.

## Browser release

The combined browser client in `frontend/` is distributed under [GPL version 3](GPL-3.0.txt), with the Maia worker and model release under [AGPL version 3](AGPL-3.0.txt). Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components retain their own notices and licenses. This grant does not cover trademarks.

From `frontend/`, run `npm ci` and `npm run build`. The build was verified with Node 26.15.1 and npm 11.21.3. Run `npm run test:engines` for the browser engine unit tests. The client expects the HumblePawn HTTP API at the same origin. Dependency terms are in [NOTICES.md](NOTICES.md), the [Tailwind CSS license](frontend/public/TAILWINDCSS-LICENSE.txt) and the [ONNX Runtime license](ONNX-Runtime-LICENSE.txt). The [earlier Chessground browser release](https://github.com/keegang22/humblepawn-open-source/tree/341130002b8a5a1089f774616dc22c87bc61a1f1) remains available.

## Engine releases

* [Stockfish.js 19.0.2 source and build scripts](https://github.com/nmrugg/stockfish.js/tree/v19.0.2) by Nathan Rugg, the Stockfish developers and contributors, GPL version 3. The three single, lite single and multithreaded builds come from the unmodified `stockfish@19.0.2` npm package. Use `npm pack stockfish@19.0.2` and compare the extracted JS and WASM with the manifest hashes.
* The [Maia-3 upstream code](https://github.com/CSSLab/maia3), adapted browser codec and worker in `frontend/src/engines/{chessMoveCodec,maia3Worker}.ts`, and conversion tools in `scripts/engines` are provided under [AGPL version 3](AGPL-3.0.txt). Copyright CSSLab, University of Toronto, Maia-3 and HumblePawn contributors. The official [5M](https://huggingface.co/UofTCSSLab/Maia3-5M) and [23M](https://huggingface.co/UofTCSSLab/Maia3-23M) model cards direct readers to the Maia-3 repository for code and weights licensing; that repository includes an AGPL-3.0 license. HumblePawn's [live engine manifest](https://assets.humblepawn.org/engines/manifest.json) currently lists hosted, converted 5M and 23M ONNX checkpoints as AGPL-3.0 and publishes their asset URLs and SHA-256 hashes. The checkpoint files are served from the engine CDN and are not included in this repository. The export script and build instructions here are for reproducing those conversions from upstream checkpoints.
* With authorized checkpoints, install `maia3==0.1.0 torch python-chess numpy huggingface-hub onnx onnxruntime` in an isolated Python environment. From the repository root run `python scripts/engines/export_maia3_onnx.py --out-dir dist-engines/maia3` for FP32 opset 17 and parity verification. The Node fallback uses the frontend dependencies installed above.
