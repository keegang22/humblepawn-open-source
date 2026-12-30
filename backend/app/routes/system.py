"""Local engine health and provider rate catalog."""

from __future__ import annotations

from fastapi import APIRouter, Request

from backend.app.config import get_engine_cdn_base_url, get_engine_execution_mode, is_coop_coep_enabled
from backend.app.engines.stockfish_pool import StockfishPool
from backend.app.pricing import MODEL_PRICING, RATES_VERIFIED_DATE
from backend.app.schemas import DeploymentConfig, HealthResponse, PricingCatalogResponse, PricingModelInfo

router = APIRouter()


@router.get("/api/health", response_model=HealthResponse)
def health_check(request: Request) -> HealthResponse:
    pool: StockfishPool | None = getattr(request.app.state, "stockfish_pool", None)
    ready = bool(
        pool is not None
        and getattr(pool, "_started", False)
        and not getattr(pool, "_closed", True)
        and (getattr(pool, "_reserved", False) or len(getattr(pool, "_all_workers", [])) > 0)
    )
    version = pool.engine_version if pool is not None else "unavailable"
    mode = get_engine_execution_mode()
    return HealthResponse(
        # A browser-engine server is healthy without a native engine.
        status="ok" if ready or mode == "client_wasm" else "degraded",
        engine_ready=ready,
        stockfish_version=version,
        engine_execution_mode=mode,
    )


@router.get("/api/config", response_model=DeploymentConfig)
def deployment_config() -> DeploymentConfig:
    return DeploymentConfig(
        engine_execution_mode=get_engine_execution_mode(),
        engine_cdn_base_url=get_engine_cdn_base_url(),
        cross_origin_isolation=is_coop_coep_enabled(),
    )


@router.get("/api/pricing", response_model=PricingCatalogResponse)
def get_pricing_catalog() -> PricingCatalogResponse:
    models = [
        PricingModelInfo(
            model_id=model_id,
            provider=entry["provider"],
            display_name=entry["display_name"],
            rates_verified_date=entry["rates_verified_date"],
            input_per_1m=entry["input_per_1m"],
            cached_input_per_1m=entry["cached_input_per_1m"],
            output_per_1m=entry["output_per_1m"],
            long_context_threshold=entry["long_context_threshold"],
        )
        for model_id, entry in MODEL_PRICING.items()
    ]
    return PricingCatalogResponse(
        rates_verified_date=RATES_VERIFIED_DATE,
        models=models,
    )
