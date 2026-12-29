"""Read the public R2 engine inventory without downloading or running binaries."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator

from backend.app.config import get_engine_cdn_base_url


class Asset(BaseModel):
    role: str
    url: str
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[A-Fa-f0-9]{64}$")


class Tier(BaseModel):
    id: str
    family: Literal["stockfish", "maia3"]
    totalBytes: int = Field(gt=0)
    assets: list[Asset] = Field(min_length=1)


class EngineManifest(BaseModel):
    schemaVersion: Literal[1]
    manifestVersion: str = Field(min_length=1)
    baseUrl: str
    stockfish: dict[str, Tier] = Field(min_length=1)
    maia3: dict[str, Tier]

    @model_validator(mode="after")
    def check_inventory(self) -> EngineManifest:
        if not {"maia3-5m", "maia3-23m"} <= self.maia3.keys():
            raise ValueError("Missing required Maia-3 tier")
        for family, tiers in (("maia3", self.maia3), ("stockfish", self.stockfish)):
            for name, tier in tiers.items():
                if tier.id != name or tier.family != family:
                    raise ValueError("Tier identity mismatch")
                if sum(asset.bytes for asset in tier.assets) != tier.totalBytes:
                    raise ValueError("Tier byte count mismatch")
                if any(not a.url.startswith(self.baseUrl.rstrip("/") + "/engines/") for a in tier.assets):
                    raise ValueError("Asset outside the configured engine directory")
        return self


def load_manifest(*, client: httpx.Client | None = None) -> EngineManifest:
    """Fetch metadata only on explicit request. Opening the API never calls R2."""
    base = get_engine_cdn_base_url()
    url = urlsplit(base)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError("Invalid public engine CDN address")
    try:
        fetch = client.get if client is not None else httpx.get
        response = fetch(f"{base}/engines/manifest.json", timeout=10.0)
        response.raise_for_status()
        catalog = EngineManifest.model_validate_json(response.content)
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"Engine catalog returned HTTP {exc.response.status_code}") from None
    except httpx.HTTPError:
        raise ValueError("Could not reach the engine catalog") from None
    except ValidationError:
        raise ValueError("Invalid engine catalog metadata") from None
    if catalog.baseUrl.rstrip("/") != base:
        raise ValueError("Engine catalog does not match configured CDN")
    return catalog
