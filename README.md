# HumblePawn corresponding source

This repository contains the corresponding source for the browser client served as `index-DiiEMuzm.js` from HumblePawn private application commit `ced4ed602bf06abe18eecd6cfdb0cfe731deaeff`, plus the independently published engine source and build tools. It contains no server implementation, account data, or model binaries. The social share image is served by the website and intentionally omitted here.

## Browser release

The combined browser client in `frontend/` is distributed under [GPL version 3](GPL-3.0.txt), with the Maia worker and model release under [AGPL version 3](AGPL-3.0.txt). Copyright 2026 HumblePawn contributors. Provided without warranty. Third-party components retain their own notices and licenses. This grant covers this published client, not the service or trademarks. The Node 22 build must produce the same browser bundle hash shown above; `npm run build` performs the TypeScript build and asset checks.

Use Node 22, enter `frontend`, run `npm ci` and then `npm run build`. The client expects the HumblePawn HTTP API at the same origin. The lockfile pins [Chessground 9.2.1](https://www.npmjs.com/package/chessground/v/9.2.1), including its TypeScript source. See [dependency notices](NOTICES.md) and the [ONNX Runtime license](ONNX-Runtime-LICENSE.txt).

## Engine releases

* [Stockfish.js 19.0.2 source and build scripts](https://github.com/nmrugg/stockfish.js/tree/v19.0.2) by Nathan Rugg, the Stockfish developers and contributors, GPL version 3. The three single, lite single and multithreaded builds come from the unmodified `stockfish@19.0.2` npm package. Use `npm pack stockfish@19.0.2` and compare the extracted JS and WASM with the manifest hashes.
* The [Maia-3 upstream code](https://github.com/CSSLab/maia3), adapted browser codec and worker in `frontend/src/engines/{chessMoveCodec,maia3Worker}.ts`, and conversion tools in `scripts/engines` are provided under [AGPL version 3](AGPL-3.0.txt). Copyright CSSLab, University of Toronto, Maia-3 and HumblePawn contributors. The official [5M](https://huggingface.co/UofTCSSLab/Maia3-5M) and [23M](https://huggingface.co/UofTCSSLab/Maia3-23M) model cards direct users to the Maia-3 repository for code and weights licensing; the repository is AGPL-3.0. The ONNX checkpoints are hosted separately and are not included in this repository. Review the upstream license and model card for the exact checkpoint before redistributing it.
* With authorized checkpoints, install `maia3==0.1.0 torch python-chess numpy huggingface-hub onnx onnxruntime` in an isolated Python environment. From the repository root run `python scripts/engines/export_maia3_onnx.py --out-dir dist-engines/maia3` for FP32 opset 17 and parity verification. The Node fallback uses the frontend dependencies installed above.
