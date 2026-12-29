# Third-Party Engine, Runtime & Browser Licenses

This document tracks the exact license terms, copyright attributions, and upstream source links for the browser-cached chess engines and inference runtime distributed from Cloudflare R2 (`https://assets.humblepawn.org/engines/`). It provides technical provenance and license attribution notices only (not legal advice).

All browser fetches to R2 (`manifest.json` and engine binaries) use `mode: "cors"` and `credentials: "omit"` so no auth cookies or personal data are sent. SHA-256 digests for unexported/unuploaded assets are not hardcoded here; they are populated by `scripts/engines/export_maia3_onnx.py` and the generated `manifest.json` at publish time.

---

## 1. Stockfish 19 & `nmrugg/stockfish.js`

- **License:** GNU General Public License v3.0 (**GPL-3.0**)
- **Canonical License Text:** https://www.gnu.org/licenses/gpl-3.0.html
- **Versions Used:**
  - Engine: `Stockfish 19` (`id name Stockfish 19`, `id author the Stockfish developers (see AUTHORS file)`)
  - WebAssembly distribution: `stockfish` npm / `nmrugg/stockfish.js` release `v19.0.2`
- **Upstream Source Repositories:**
  - Stockfish engine: https://github.com/official-stockfish/Stockfish
  - Stockfish.js WASM build: https://github.com/nmrugg/stockfish.js (releases: https://github.com/nmrugg/stockfish.js/releases)
- **Execution Boundary:** Isolated same-origin Blob Web Worker communicating strictly via UCI text commands (`postMessage`).
- **SHA-256 Digests:** Populated in `manifest.json` at upload time.
- **Hosted Variants:**
  - `stockfish-19-lite-single.js` / `stockfish-19-lite-single.wasm`
  - `stockfish-19-single.js` / `stockfish-19-single.wasm`
  - `stockfish-19.js` / `stockfish-19.wasm`
- **Copyright Notice:** Stockfish is Copyright (C) the Stockfish developers (see upstream `AUTHORS`). `stockfish.js` is Copyright (C) Nathan Rugg and contributors, distributed under GPL-3.0.
- **Corresponding Source:** Unmodified release artifacts from `nmrugg/stockfish.js` (`19.0.2`). Full source code is available at the upstream repositories linked above.

---

## 2. Maia-3 Neural Models (`CSSLab/maia3` & `UofTCSSLab/Maia3-*`)

- **Code license** — GNU Affero General Public License v3.0 (**AGPL-3.0**). This notice grants no rights to model weights.
- **Canonical License Text:** https://www.gnu.org/licenses/agpl-3.0.html
- **Version Used:** `maia3` `0.1.0`
- **Upstream Source & Paper:**
  - Code repository: https://github.com/CSSLab/maia3
  - Model collection: https://huggingface.co/collections/MaiaChess/maia3
  - Paper: https://arxiv.org/abs/2605.19091
- **Checkpoints Exported:**
  - `maia3-5m`: https://huggingface.co/UofTCSSLab/Maia3-5M (`maia3-5m.pt`)
  - `maia3-23m`: https://huggingface.co/UofTCSSLab/Maia3-23M (`maia3-23m.pt`)
  - `maia3-79m` (optional desktop-only tier): https://huggingface.co/UofTCSSLab/Maia3-79M (`maia3-79m.pt`)
- **Copyright Notice:** Copyright (C) University of Toronto Computational Social Science Lab (CSSLab) and Maia-3 contributors. Licensed under GNU AGPL-3.0 (Version 3, 19 November 2007).
- [Worker, codec, conversion scripts and license texts](https://github.com/keegang22/humblepawn-open-source)
  - Export & parity verification script in this repository: `scripts/engines/export_maia3_onnx.py`
  - Browser tokenization/codec implementation matching `CSSLab/maia3` `0.1.0`: `frontend/src/engines/chessMoveCodec.ts`
  - Upstream checkpoint weights remain available at the Hugging Face links above.

---

## 3. ONNX Runtime Web (`microsoft/onnxruntime`)

- **License:** **MIT License**
- **Canonical License Text:** https://github.com/microsoft/onnxruntime/blob/main/LICENSE
- **Version Used:** `onnxruntime-web` `1.31.1`
- **Upstream Source Repository:** https://github.com/microsoft/onnxruntime
- **Hosted Runtime Binaries:**
  - `ort-wasm-simd-threaded.mjs` / `ort-wasm-simd-threaded.wasm`
  - `ort-wasm-simd-threaded.jsep.mjs` / `ort-wasm-simd-threaded.jsep.wasm`
- **Copyright Notice:** Copyright (c) Microsoft Corporation. Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, subject to the license conditions in the MIT License linked above.

## 4. Tailwind CSS

The browser stylesheet uses Tailwind CSS 4.3.5 under the MIT License. Copyright (c) Tailwind Labs, Inc. The web build includes the [package license](frontend/public/TAILWINDCSS-LICENSE.txt) alongside the generated dependency notices.
