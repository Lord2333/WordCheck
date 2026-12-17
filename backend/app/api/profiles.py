from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from app.api import get_db, get_profile_repo
from app.engine.desensitizer import Desensitizer
from app.models.schemas import DocumentBlock

router = APIRouter(tags=["profiles"])


class CreateProfileRequest(BaseModel):
    name: str
    description: str = ""
    enabled_rules: dict[str, bool] | None = None
    llm_system_prompt: str | None = None
    llm_checklist: list[str] | None = None
    tag_ids: list[str] | None = None
    primary_tag_id: str | None = None


class UpdateProfileRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    enabled_rules: dict[str, bool] | None = None
    llm_system_prompt: str | None = None
    llm_checklist: list[str] | None = None
    tag_ids: list[str] | None = None
    primary_tag_id: str | None = None


class CreateDesensitizeRuleRequest(BaseModel):
    name: str
    match_type: str = "exact"
    pattern: str
    category: str = "SENSITIVE"
    is_active: bool = True


class UpdateDesensitizeRuleRequest(BaseModel):
    name: str | None = None
    match_type: str | None = None
    pattern: str | None = None
    category: str | None = None
    is_active: bool | None = None


class TestDesensitizeRequest(BaseModel):
    text: str
    rules: list[dict[str, Any]] | None = None


@router.get("/profiles")
async def list_profiles(request: Request) -> list[dict[str, Any]]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(repo.list_profiles)


@router.post("/profiles")
async def create_profile(body: CreateProfileRequest, request: Request) -> dict[str, Any]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(
        repo.create_profile,
        name=body.name,
        description=body.description,
        enabled_rules=body.enabled_rules,
        llm_system_prompt=body.llm_system_prompt,
        llm_checklist=body.llm_checklist,
        tag_ids=body.tag_ids,
        primary_tag_id=body.primary_tag_id,
    )


@router.get("/profiles/{profile_id}")
async def get_profile(profile_id: str, request: Request) -> dict[str, Any]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(repo.get_profile, profile_id)


@router.put("/profiles/{profile_id}")
async def update_profile(
    profile_id: str,
    body: UpdateProfileRequest,
    request: Request,
) -> dict[str, Any]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(
        repo.update_profile,
        profile_id=profile_id,
        name=body.name,
        description=body.description,
        enabled_rules=body.enabled_rules,
        llm_system_prompt=body.llm_system_prompt,
        llm_checklist=body.llm_checklist,
        tag_ids=body.tag_ids,
        primary_tag_id=body.primary_tag_id,
    )


@router.delete("/profiles/{profile_id}")
async def delete_profile(profile_id: str, request: Request) -> dict[str, Any]:
    repo = get_profile_repo(request)
    await asyncio.to_thread(repo.delete_profile, profile_id)
    return {"deleted": True, "profile_id": profile_id}


@router.get("/desensitize-rules")
async def list_desensitize_rules(
    request: Request,
    active_only: bool = Query(default=False),
) -> list[dict[str, Any]]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(repo.list_desensitize_rules, active_only=active_only)


@router.post("/desensitize-rules/test")
async def test_desensitize_rules(
    body: TestDesensitizeRequest,
    request: Request,
) -> dict[str, Any]:
    repo = get_profile_repo(request)

    def _run_test() -> dict[str, Any]:
        rule_dicts = (
            body.rules
            if body.rules is not None
            else repo.list_desensitize_rules(active_only=True)
        )
        desensitizer = Desensitizer.from_dicts(rule_dicts)
        session = desensitizer.create_session()
        probe = DocumentBlock(
            block_id="preview",
            block_type="paragraph",
            order_index=0,
            original_text=body.text,
            text=body.text,
        )
        preview = session.preview([probe])
        masked_text = preview["items"][0]["masked_text"] if preview["items"] else body.text
        restored_text = session.restore_text(masked_text)
        return {
            "masked_text": masked_text,
            "restored_text": restored_text,
            "mappings": preview["mappings"],
            "total_hits": preview["total_hits"],
        }

    return await asyncio.to_thread(_run_test)


@router.post("/desensitize-rules")
async def create_desensitize_rule(
    body: CreateDesensitizeRuleRequest,
    request: Request,
) -> dict[str, Any]:
    repo = get_profile_repo(request)
    return await asyncio.to_thread(
        repo.upsert_desensitize_rule,
        name=body.name,
        match_type=body.match_type,
        pattern=body.pattern,
        category=body.category,
        is_active=body.is_active,
    )


@router.put("/desensitize-rules/{rule_id}")
async def update_desensitize_rule(
    rule_id: str,
    body: UpdateDesensitizeRuleRequest,
    request: Request,
) -> dict[str, Any]:
    db = get_db(request)
    repo = get_profile_repo(request)

    def _update() -> dict[str, Any]:
        with db.connect() as conn:
            row = conn.execute(
                """
                SELECT id, name, match_type, pattern, category, is_active
                FROM desensitize_rules
                WHERE id = ?
                """,
                (rule_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Desensitize rule not found: {rule_id}")
            existing = dict(row)

        return repo.upsert_desensitize_rule(
            name=existing["name"] if body.name is None else body.name,
            match_type=existing["match_type"] if body.match_type is None else body.match_type,
            pattern=existing["pattern"] if body.pattern is None else body.pattern,
            category=existing["category"] if body.category is None else body.category,
            is_active=(
                bool(existing["is_active"]) if body.is_active is None else body.is_active
            ),
            rule_id=rule_id,
        )

    return await asyncio.to_thread(_update)


@router.delete("/desensitize-rules/{rule_id}")
async def delete_desensitize_rule(rule_id: str, request: Request) -> dict[str, Any]:
    repo = get_profile_repo(request)
    await asyncio.to_thread(repo.delete_desensitize_rule, rule_id)
    return {"deleted": True, "rule_id": rule_id}
