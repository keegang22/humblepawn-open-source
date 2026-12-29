"""Optional SPA hosting. The API has no frontend runtime dependencies."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.paths import BACKEND_DIR, IN_CHECKOUT


def mount_frontend(application: FastAPI, frontend_dist_dir: Path | str | None) -> None:
    if frontend_dist_dir is None and not IN_CHECKOUT:
        return
    resolved_dist = (
        Path(frontend_dist_dir) if frontend_dist_dir is not None
        else BACKEND_DIR.parent / "frontend" / "dist"
    )
    if resolved_dist.is_dir() and (resolved_dist / "index.html").is_file():
        assets_dir = resolved_dist / "assets"
        if assets_dir.is_dir():
            application.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="frontend-assets",
            )

        @application.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def serve_spa(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            dist_root = resolved_dist.resolve()
            if full_path in {"", "drills/review", "drills/review/"}:
                return FileResponse(dist_root / "index.html")
            candidate = (dist_root / full_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_dir():
                candidate = (candidate / "index.html").resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
            raise HTTPException(status_code=404, detail="Page not found")
