# syntax=docker/dockerfile:1
FROM node:22-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
# The build publishes this repository file with the site.
COPY THIRD-PARTY-NOTICES.md ../
ARG VITE_ENGINE_CDN_BASE_URL=https://assets.humblepawn.org
ENV VITE_ENGINE_CDN_BASE_URL=${VITE_ENGINE_CDN_BASE_URL}
RUN npm run build

FROM python:3.12-slim AS runtime
WORKDIR /app
ARG VITE_ENGINE_CDN_BASE_URL=https://assets.humblepawn.org
ENV PYTHONDONTWRITEBYTECODE=1 \
    APP_ENV=production \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/app/src \
    HUMBLEPAWN_ENGINE_MODE=stockfish-only \
    STOCKFISH_POOL_SIZE=1 \
    STOCKFISH_HASH_MB=32 \
    ENGINE_CDN_BASE_URL=${VITE_ENGINE_CDN_BASE_URL} \
    ENABLE_COOP_COEP=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system humblepawn \
    && useradd --system --create-home --gid humblepawn humblepawn

COPY artifacts/lock.json ./artifacts/lock.json
# Build with --build-arg INCLUDE_STOCKFISH=false only for ENGINE_EXECUTION_MODE=client_wasm.
ARG INCLUDE_STOCKFISH=true
RUN <<'PY' python
import hashlib
import json
import os
import shutil
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

if os.environ["INCLUDE_STOCKFISH"] == "false":
    raise SystemExit(0)

name = "stockfish-linux-x86-64-universal.tar.gz"
asset = json.loads(Path("artifacts/lock.json").read_bytes())["assets"][name]
binary = Path("/usr/local/bin/stockfish")
license_path = Path("/usr/local/share/doc/stockfish/Copying.txt")

with TemporaryDirectory() as temp:
    archive_path = Path(temp) / name
    with urlopen(asset["url"], timeout=180) as response, archive_path.open("wb") as output:
        shutil.copyfileobj(response, output)
    with archive_path.open("rb") as archive_file:
        if hashlib.file_digest(archive_file, "sha256").hexdigest() != asset["sha256"]:
            raise SystemExit("Stockfish archive checksum mismatch")
    with tarfile.open(archive_path, "r:gz") as archive:
        license_path.parent.mkdir(parents=True, exist_ok=True)
        for member_name, destination in ((asset["member"], binary), ("stockfish/Copying.txt", license_path)):
            with archive.extractfile(member_name) as member, destination.open("wb") as output:
                shutil.copyfileobj(member, output)

with binary.open("rb") as binary_file:
    if hashlib.file_digest(binary_file, "sha256").hexdigest() != asset["binary_sha256"]:
        raise SystemExit("Stockfish binary checksum mismatch")
binary.chmod(0o755)
local = Path("artifacts/local")
local.mkdir(exist_ok=True)
(local / Path(asset["member"]).name).hardlink_to(binary)
Path("/usr/local/share/stockfish.sha256").write_text(f"{asset['binary_sha256']}  {binary}\n")
PY
RUN if [ "$INCLUDE_STOCKFISH" != "false" ]; then \
        handshake="$(printf 'uci\nquit\n' | /usr/local/bin/stockfish)" \
        && printf '%s\n' "$handshake" | grep -Fx 'id name Stockfish 19' \
        && printf '%s\n' "$handshake" | grep -Fx 'uciok'; \
    fi

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r ./backend/requirements.txt

COPY backend/ ./backend/
COPY configs/ ./configs/
COPY src/chess_coach/ ./src/chess_coach/
RUN if [ "$INCLUDE_STOCKFISH" != "false" ]; then \
        python -c "from chess_coach.api.embedded import load_settings, resolve_verified_stockfish_binary; load_settings(); resolve_verified_stockfish_binary()"; \
    fi
COPY --from=frontend-build /app/frontend/dist ./frontend/dist
USER humblepawn

# A missing binary leaves a default (local) server unable to start, which is intended.
CMD ["sh", "-c", "if [ -e /usr/local/share/stockfish.sha256 ]; then sha256sum --check /usr/local/share/stockfish.sha256 || exit 1; export STOCKFISH_PATH=/usr/local/bin/stockfish; fi; exec uvicorn backend.app.main:app --host 0.0.0.0 --port \"${PORT:-10000}\""]
