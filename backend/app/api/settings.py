from __future__ import annotations

import asyncio
import math
import sqlite3
import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api import get_config, get_db
from app.config import RuntimeConfig
from app.db.crypto import SecretBox, mask_api_key
from app.engine.llm_reviewer import (
    LlmEndpointConfig,
    test_endpoint_connectivity,
    validate_llm_egress,
)
from app.services.review_orchestrator import EndpointNotFoundError

router = APIRouter(prefix="/settings", tags=["settings"])


class CreateEndpointRequest(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    model: str
    temperature: float = 0.1
    max_chunk_chars: int = 3000
    concurrency: int = 2
    timeout_sec: int = 60
    is_default: bool = False


class UpdateEndpointRequest(BaseModel):
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    model: str | None = None
    temperature: float | None = None
    max_chunk_chars: int | None = None
    concurrency: int | None = None
    timeout_sec: int | None = None
    is_default: bool | None = None


def _validate_endpoint_fields(
    *,
    name: str,
    base_url: str,
    model: str,
    temperature: float,
    max_chunk_chars: int,
    concurrency: int,
    timeout_sec: int,
) -> tuple[str, str, str]:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Endpoint name must not be empty")

    clean_url = base_url.strip()
    if not clean_url or "\\" in clean_url or any(ch.isspace() or ord(ch) < 32 for ch in clean_url):
        raise ValueError(f"Invalid base_url: {base_url!r}")
    parsed = urlsplit(clean_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("base_url must be a valid http:// or https:// URL with a hostname")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in base_url: {base_url!r}") from exc

    clean_model = model.strip()
    if not clean_model:
        raise ValueError("Endpoint model must not be empty")

    if not math.isfinite(temperature) or temperature < 0.0 or temperature > 2.0:
        raise ValueError("temperature must be between 0.0 and 2.0")
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be a positive integer")
    if concurrency <= 0:
        raise ValueError("concurrency must be a positive integer")
    if timeout_sec <= 0:
        raise ValueError("timeout_sec must be a positive integer")

    return clean_name, clean_url, clean_model


def _decrypt_api_key(encrypted: str, config: RuntimeConfig) -> str:
    if not encrypted:
        return ""
    return SecretBox(config.secret_key_path).decrypt(encrypted)


def _encrypt_api_key(plaintext: str, config: RuntimeConfig) -> str:
    if not plaintext:
        return ""
    return SecretBox(config.secret_key_path).encrypt(plaintext)


def _serialize_endpoint(row: sqlite3.Row, config: RuntimeConfig) -> dict[str, Any]:
    encrypted = str(row["api_key_encrypted"] or "")
    decrypted = _decrypt_api_key(encrypted, config) if encrypted else ""
    return {
        "id": row["id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "api_key_masked": mask_api_key(decrypted),
        "model": row["model"],
        "temperature": float(row["temperature"]),
        "max_chunk_chars": int(row["max_chunk_chars"]),
        "concurrency": int(row["concurrency"]),
        "timeout_sec": int(row["timeout_sec"]),
        "is_default": bool(row["is_default"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.get("/endpoints")
async def list_endpoints(request: Request) -> list[dict[str, Any]]:
    db = get_db(request)
    config = get_config(request)

    def _list() -> list[dict[str, Any]]:
        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, base_url, api_key_encrypted, model,
                       temperature, max_chunk_chars, concurrency, timeout_sec,
                       is_default, created_at, updated_at
                FROM llm_endpoints
                ORDER BY is_default DESC, created_at ASC, id ASC
                """
            ).fetchall()
            return [_serialize_endpoint(row, config) for row in rows]

    return await asyncio.to_thread(_list)


@router.post("/endpoints")
async def create_endpoint(body: CreateEndpointRequest, request: Request) -> dict[str, Any]:
    db = get_db(request)
    config = get_config(request)

    def _create() -> dict[str, Any]:
        clean_name, clean_url, clean_model = _validate_endpoint_fields(
            name=body.name,
            base_url=body.base_url,
            model=body.model,
            temperature=body.temperature,
            max_chunk_chars=body.max_chunk_chars,
            concurrency=body.concurrency,
            timeout_sec=body.timeout_sec,
        )
        ep_id = f"ep_{uuid.uuid4().hex[:12]}"
        cleaned_key = body.api_key.strip()
        encrypted = _encrypt_api_key(cleaned_key, config) if cleaned_key else ""

        with db.connect() as conn:
            if body.is_default:
                conn.execute("UPDATE llm_endpoints SET is_default = 0")
            conn.execute(
                """
                INSERT INTO llm_endpoints (
                    id, name, base_url, api_key_encrypted, model,
                    temperature, max_chunk_chars, concurrency, timeout_sec, is_default
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ep_id,
                    clean_name,
                    clean_url,
                    encrypted,
                    clean_model,
                    float(body.temperature),
                    int(body.max_chunk_chars),
                    int(body.concurrency),
                    int(body.timeout_sec),
                    1 if body.is_default else 0,
                ),
            )
            row = conn.execute(
                """
                SELECT id, name, base_url, api_key_encrypted, model,
                       temperature, max_chunk_chars, concurrency, timeout_sec,
                       is_default, created_at, updated_at
                FROM llm_endpoints
                WHERE id = ?
                """,
                (ep_id,),
            ).fetchone()
            assert row is not None
            return _serialize_endpoint(row, config)

    return await asyncio.to_thread(_create)


@router.put("/endpoints/{endpoint_id}")
async def update_endpoint(
    endpoint_id: str,
    body: UpdateEndpointRequest,
    request: Request,
) -> dict[str, Any]:
    db = get_db(request)
    config = get_config(request)

    def _update() -> dict[str, Any]:
        with db.connect() as conn:
            existing = conn.execute(
                """
                SELECT id, name, base_url, api_key_encrypted, model,
                       temperature, max_chunk_chars, concurrency, timeout_sec,
                       is_default, created_at, updated_at
                FROM llm_endpoints
                WHERE id = ?
                """,
                (endpoint_id,),
            ).fetchone()
            if existing is None:
                raise EndpointNotFoundError(f"LLM endpoint not found: {endpoint_id}")

            new_name = existing["name"] if body.name is None else body.name
            new_url = existing["base_url"] if body.base_url is None else body.base_url
            new_model = existing["model"] if body.model is None else body.model
            new_temp = (
                float(existing["temperature"])
                if body.temperature is None
                else float(body.temperature)
            )
            new_chunk = (
                int(existing["max_chunk_chars"])
                if body.max_chunk_chars is None
                else int(body.max_chunk_chars)
            )
            new_conc = (
                int(existing["concurrency"])
                if body.concurrency is None
                else int(body.concurrency)
            )
            new_timeout = (
                int(existing["timeout_sec"])
                if body.timeout_sec is None
                else int(body.timeout_sec)
            )
            new_default = (
                bool(existing["is_default"])
                if body.is_default is None
                else bool(body.is_default)
            )

            clean_name, clean_url, clean_model = _validate_endpoint_fields(
                name=new_name,
                base_url=new_url,
                model=new_model,
                temperature=new_temp,
                max_chunk_chars=new_chunk,
                concurrency=new_conc,
                timeout_sec=new_timeout,
            )

            cleaned_key = body.api_key.strip() if body.api_key is not None else None
            if body.clear_api_key:
                new_encrypted = ""
            elif cleaned_key:
                new_encrypted = _encrypt_api_key(cleaned_key, config)
            else:
                # Preserve existing encrypted key when api_key is omitted or empty.
                new_encrypted = str(existing["api_key_encrypted"] or "")

            if new_default:
                conn.execute(
                    "UPDATE llm_endpoints SET is_default = 0 WHERE id != ?",
                    (endpoint_id,),
                )

            conn.execute(
                """
                UPDATE llm_endpoints
                SET name = ?,
                    base_url = ?,
                    api_key_encrypted = ?,
                    model = ?,
                    temperature = ?,
                    max_chunk_chars = ?,
                    concurrency = ?,
                    timeout_sec = ?,
                    is_default = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (
                    clean_name,
                    clean_url,
                    new_encrypted,
                    clean_model,
                    new_temp,
                    new_chunk,
                    new_conc,
                    new_timeout,
                    1 if new_default else 0,
                    endpoint_id,
                ),
            )
            row = conn.execute(
                """
                SELECT id, name, base_url, api_key_encrypted, model,
                       temperature, max_chunk_chars, concurrency, timeout_sec,
                       is_default, created_at, updated_at
                FROM llm_endpoints
                WHERE id = ?
                """,
                (endpoint_id,),
            ).fetchone()
            assert row is not None
            return _serialize_endpoint(row, config)

    return await asyncio.to_thread(_update)


@router.delete("/endpoints/{endpoint_id}")
async def delete_endpoint(endpoint_id: str, request: Request) -> dict[str, Any]:
    db = get_db(request)

    def _delete() -> None:
        with db.connect() as conn:
            cur = conn.execute("DELETE FROM llm_endpoints WHERE id = ?", (endpoint_id,))
            if cur.rowcount == 0:
                raise EndpointNotFoundError(f"LLM endpoint not found: {endpoint_id}")

    await asyncio.to_thread(_delete)
    return {"deleted": True, "id": endpoint_id}


@router.post("/endpoints/{endpoint_id}/test")
async def test_endpoint(endpoint_id: str, request: Request) -> dict[str, Any]:
    db = get_db(request)
    config = get_config(request)

    def _load_row() -> dict[str, Any]:
        with db.connect() as conn:
            row = conn.execute(
                """
                SELECT id, name, base_url, api_key_encrypted, model,
                       temperature, max_chunk_chars, concurrency, timeout_sec
                FROM llm_endpoints
                WHERE id = ?
                """,
                (endpoint_id,),
            ).fetchone()
            if row is None:
                raise EndpointNotFoundError(f"LLM endpoint not found: {endpoint_id}")
            return dict(row)

    row_dict = await asyncio.to_thread(_load_row)
    base_url = str(row_dict["base_url"])

    # Enforce offline_only (403) and lan_llm_only (403) BEFORE touching SecretBox or network.
    await asyncio.to_thread(validate_llm_egress, base_url, config)

    encrypted = str(row_dict["api_key_encrypted"] or "")
    api_key = (
        await asyncio.to_thread(_decrypt_api_key, encrypted, config) if encrypted else ""
    )
    ep_cfg = LlmEndpointConfig(
        base_url=base_url,
        api_key=api_key,
        model=str(row_dict["model"]),
        temperature=float(row_dict["temperature"]),
        max_chunk_chars=int(row_dict["max_chunk_chars"]),
        concurrency=int(row_dict["concurrency"]),
        timeout_sec=int(row_dict["timeout_sec"]),
    )
    client_factory = getattr(request.app.state, "llm_client_factory", None)
    return await test_endpoint_connectivity(ep_cfg, config, client_factory=client_factory)
