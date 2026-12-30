# HumblePawn browser client

This directory contains the GPL-3.0 browser client source corresponding to the release described in the repository root README. Third-party notices are in `../NOTICES.md`.

Build with Node 26.15.1 and npm 11.21.3.

```sh
npm ci
npm run build
```

The application expects the HumblePawn API at the same origin. Browser engine binaries and the separately served social share image are not included here.
