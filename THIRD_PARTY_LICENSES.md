# Third-Party Engine, Runtime & Browser Licenses

This document tracks the exact license terms, copyright attributions, and upstream source links for the browser-cached chess engine distributed from Cloudflare R2 (`https://assets.humblepawn.org/engines/`). It provides technical provenance and license attribution notices only (not legal advice).

All browser fetches to R2 (`manifest.json` and engine binaries) use `mode: "cors"` and `credentials: "omit"` so no auth cookies or personal data are sent. SHA-256 digests for unexported/unuploaded assets are not hardcoded here; they are populated by the generated `manifest.json` at publish time.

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

## 2. Tailwind CSS

The browser stylesheet uses Tailwind CSS 4.3.5 under the MIT License. Copyright (c) Tailwind Labs, Inc. The web build includes the [package license](frontend/public/TAILWINDCSS-LICENSE.txt) alongside the generated dependency notices.
