# HumblePawn corresponding source

This repository covers the Chessground-based browser release served as `index-DnI06-z4.js` and the browser engines in [manifest 2026.12.18.1](https://assets.humblepawn.org/engines/manifest.json). It contains no server implementation, account data or model binaries.

## Browser release

The combined browser client in `frontend/` is distributed under [GPL version 3](GPL-3.0.txt), with the separate Maia worker terms below. Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components retain their own notices and licenses. This grant covers this published client, not the service, its trademarks or future versions. The source link was updated on 2026-12-20 to point here. The old release used a different link. Branding assets served separately by the website are omitted.

Use Node 22, enter `frontend`, run `npm ci` and then `npm run build`. The client expects the HumblePawn HTTP API at the same origin. The lockfile pins [Chessground 9.2.1](https://www.npmjs.com/package/chessground/v/9.2.1), including its TypeScript source. See [dependency notices](NOTICES.md) and the [ONNX Runtime license](ONNX-Runtime-LICENSE.txt).

## Engine releases

* [Stockfish.js 19.0.2 source and build scripts](https://github.com/nmrugg/stockfish.js/tree/v19.0.2) by Nathan Rugg, the Stockfish developers and contributors, GPL version 3. The three single, lite single and multithreaded builds come from the unmodified `stockfish@19.0.2` npm package. Use `npm pack stockfish@19.0.2` and compare the extracted JS and WASM with the manifest hashes.
* The [Maia-3 upstream code](https://github.com/CSSLab/maia3), the adapted browser codec and worker in `frontend/src/engines/{chessMoveCodec,maia3Worker}.ts` and the conversion tools in `scripts/engines` are provided under [AGPL version 3](AGPL-3.0.txt). Copyright CSSLab, University of Toronto, Maia-3 and HumblePawn contributors. The browser adaptation and ONNX conversion target version 0.1.0. No license to model weights is granted here. Consult the original [5M](https://huggingface.co/UofTCSSLab/Maia3-5M) and [23M](https://huggingface.co/UofTCSSLab/Maia3-23M) publishers for checkpoint terms.
* With authorized checkpoints, install `maia3==0.1.0 torch python-chess numpy huggingface-hub onnx onnxruntime` in an isolated Python environment. From the repository root run `python scripts/engines/export_maia3_onnx.py --out-dir dist-engines/maia3` for FP32 opset 17 and parity verification. The Node fallback uses the frontend dependencies installed above.
