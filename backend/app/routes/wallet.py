"""Logged-in encrypted keys and budget metadata."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request

from backend.app.auth import require_current_user
from backend.app.crypto import KeyVault, mask_key_last4
from backend.app.db import (
    byok_spend,
    delete_user_api_key,
    get_connection,
    get_user_api_key_record,
    list_user_api_keys,
    update_user_api_key_budget,
    upsert_user_api_key,
)
from backend.app.schemas import WalletKeyStatus, WalletKeyUpsertRequest, WalletKeysResponse

router = APIRouter()


def _build_wallet_keys_response(conn: Any, user_id: str) -> WalletKeysResponse:
    rows = {str(r["provider"]): r for r in list_user_api_keys(conn, user_id)}
    keys_map: dict[Literal["gemini", "openai"], WalletKeyStatus] = {}
    for prov in ("gemini", "openai"):
        row = rows.get(prov)
        if row is not None:
            keys_map[prov] = WalletKeyStatus(
                provider=prov,
                connected=True,
                spent_usd=byok_spend(conn, user_id, prov),
                key_last4=str(row["key_last4"]),
                budget_cap_usd=(
                    float(row["budget_cap_usd"])
                    if row.get("budget_cap_usd") is not None
                    else None
                ),
                updated_at=str(row["updated_at"]),
            )
        else:
            keys_map[prov] = WalletKeyStatus(
                provider=prov,
                connected=False,
                key_last4=None,
                budget_cap_usd=None,
                updated_at=None,
            )
    return WalletKeysResponse(storage_mode="encrypted_db", keys=keys_map)


@router.get("/api/wallet/keys", response_model=WalletKeysResponse)
def wallet_list_keys(request: Request) -> WalletKeysResponse:
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        user_row = require_current_user(request, conn)
        return _build_wallet_keys_response(conn, str(user_row["user_id"]))


@router.put("/api/wallet/keys/{provider}", response_model=WalletKeysResponse)
def wallet_upsert_key(
    request: Request,
    provider: str,
    payload: WalletKeyUpsertRequest,
) -> WalletKeysResponse:
    clean_provider = provider.strip().lower()
    if clean_provider not in ("gemini", "openai"):
        raise HTTPException(
            status_code=400,
            detail="Invalid provider; expected 'gemini' or 'openai'.",
        )
    resolved_db: Path = request.app.state.db_path
    vault: KeyVault = request.app.state.key_vault
    cleaned_key = (payload.api_key or "").strip() if payload.api_key is not None else ""

    with closing(get_connection(resolved_db)) as conn:
        user_row = require_current_user(request, conn)
        uid = str(user_row["user_id"])

        if cleaned_key:
            # Never validate Gemini keys by AIza prefix: AI Studio AQ. keys are valid.
            encrypted = vault.encrypt(cleaned_key)
            last4 = mask_key_last4(cleaned_key)
            existing = get_user_api_key_record(conn, uid, clean_provider)
            budget = (
                payload.budget_cap_usd
                if "budget_cap_usd" in payload.model_fields_set
                else (
                    float(existing["budget_cap_usd"])
                    if existing is not None and existing.get("budget_cap_usd") is not None
                    else None
                )
            )
            upsert_user_api_key(
                conn,
                user_id=uid,
                provider=clean_provider,
                encrypted_key=encrypted,
                key_last4=last4,
                budget_cap_usd=budget,
            )
            conn.commit()
        elif "budget_cap_usd" in payload.model_fields_set:
            updated_meta = update_user_api_key_budget(
                conn,
                user_id=uid,
                provider=clean_provider,
                budget_cap_usd=payload.budget_cap_usd,
            )
            if updated_meta is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Save an API key for {clean_provider} before setting a budget cap.",
                )
            conn.commit()
        else:
            raise HTTPException(
                status_code=400,
                detail="An API key is required.",
            )

        return _build_wallet_keys_response(conn, uid)


@router.delete("/api/wallet/keys/{provider}", response_model=WalletKeysResponse)
def wallet_delete_key(request: Request, provider: str) -> WalletKeysResponse:
    clean_provider = provider.strip().lower()
    if clean_provider not in ("gemini", "openai"):
        raise HTTPException(
            status_code=400,
            detail="Invalid provider; expected 'gemini' or 'openai'.",
        )
    resolved_db: Path = request.app.state.db_path
    with closing(get_connection(resolved_db)) as conn:
        user_row = require_current_user(request, conn)
        uid = str(user_row["user_id"])
        delete_user_api_key(conn, uid, clean_provider)
        conn.commit()
        return _build_wallet_keys_response(conn, uid)
