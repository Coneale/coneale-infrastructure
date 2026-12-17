"""Centralized cloud provider inventory, CLI capability checks, and operations."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from control_plane.audit.logger import AuditLogger
from control_plane.authorization.scopes import ScopeValidator
from control_plane.cloud.registry import (
    SENSITIVE_CLOUD_OPERATIONS,
    check_cli_capabilities,
    get_adapter,
    list_adapters,
)
from control_plane.storage import get_store, utcnow

from ..auth.middleware import get_current_client, require_scope

router = APIRouter()


class CloudConnectBody(BaseModel):
    account_id: str | None = Field(default=None, max_length=128)
    account_name: str | None = Field(default=None, max_length=128)
    credential_path: str | None = Field(default=None, max_length=256)
    notes: str | None = Field(default=None, max_length=300)


class CloudOperationBody(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    operation: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = False


def _ensure_provider_seeded(provider: str) -> dict[str, Any]:
    store = get_store()
    existing = store.get_cloud_provider(provider)
    if existing:
        return existing
    adapter = get_adapter(provider)
    state, detail = adapter.detect_auth_state()
    return store.upsert_cloud_provider(
        {
            "provider": adapter.provider,
            "display_name": adapter.display_name,
            "auth_state": state,
            "error": None if state == "connected" else detail,
            "expenditure": {"currency": "USD", "actual": "unknown", "estimated": "unknown"},
        }
    )


@router.get("/cloud/providers")
def list_cloud_providers(client: dict = Depends(require_scope("nodes:read"))):
    providers = [_ensure_provider_seeded(adapter.provider) for adapter in list_adapters()]
    return {"providers": providers, "count": len(providers)}


@router.get("/cloud/cli-status")
def get_cloud_cli_status(
    run_auth_check: bool = True,
    client: dict = Depends(require_scope("nodes:read")),
):
    clis = check_cli_capabilities(run_auth_check=run_auth_check)
    return {"clis": clis, "count": len(clis)}


@router.get("/cloud/resources")
def list_cloud_resources(
    provider: str | None = None,
    resource_type: str | None = None,
    health: str | None = None,
    limit: int = 200,
    client: dict = Depends(require_scope("nodes:read")),
):
    resources = get_store().list_cloud_resources(
        provider=provider, resource_type=resource_type, health=health, limit=limit
    )
    return {"resources": resources, "count": len(resources)}


@router.get("/cloud/summary")
def cloud_summary(client: dict = Depends(require_scope("nodes:read"))):
    providers = [_ensure_provider_seeded(adapter.provider) for adapter in list_adapters()]
    resources = get_store().list_cloud_resources(limit=500)
    by_provider: dict[str, int] = {}
    by_type: dict[str, int] = {}
    unhealthy = 0
    for item in resources:
        by_provider[item["provider"]] = by_provider.get(item["provider"], 0) + 1
        by_type[item["resource_type"]] = by_type.get(item["resource_type"], 0) + 1
        if item.get("health") not in ("healthy", "unknown"):
            unhealthy += 1
    connected = sum(1 for p in providers if p.get("auth_state") == "connected")
    return {
        "providers_total": len(providers),
        "providers_connected": connected,
        "resources_total": len(resources),
        "resources_unhealthy": unhealthy,
        "by_provider": by_provider,
        "by_type": by_type,
        "providers": providers,
    }


@router.post("/cloud/providers/{provider}/connect")
def connect_cloud_provider(
    provider: str,
    body: CloudConnectBody,
    request: Request,
    client: dict = Depends(get_current_client),
):
    if client["client_type"] == "external-brain" or not (
        ScopeValidator.has_scope(client["scopes"], "deploy:execute")
        or ScopeValidator.has_scope(client["scopes"], "nodes:admin")
    ):
        raise HTTPException(403, "Provider connection management requires owner/deploy authorization")
    try:
        adapter = get_adapter(provider)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    config = body.model_dump(exclude_none=True)
    state, detail = adapter.detect_auth_state(config)
    saved = get_store().upsert_cloud_provider(
        {
            "provider": adapter.provider,
            "display_name": adapter.display_name,
            "auth_state": state,
            "account_id": body.account_id,
            "account_name": body.account_name,
            "config": config,
            "error": None if state == "connected" else detail,
        }
    )
    AuditLogger().log(
        client["client_id"],
        client["user"],
        "oracle",
        "cloud:connect",
        provider,
        "approved",
        state,
        request.client.host if request.client else None,
    )
    return saved


@router.post("/cloud/providers/{provider}/revoke")
def revoke_cloud_provider(
    provider: str,
    request: Request,
    client: dict = Depends(get_current_client),
):
    if client["client_type"] == "external-brain" or not (
        ScopeValidator.has_scope(client["scopes"], "deploy:execute")
        or ScopeValidator.has_scope(client["scopes"], "nodes:admin")
    ):
        raise HTTPException(403, "Provider revocation requires owner/deploy authorization")
    try:
        adapter = get_adapter(provider)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    saved = get_store().upsert_cloud_provider(
        {
            "provider": adapter.provider,
            "display_name": adapter.display_name,
            "auth_state": "revoked",
            "capabilities": [],
            "missing_permissions": [],
            "error": "Connection explicitly revoked by owner",
        }
    )
    get_store().replace_cloud_resources(provider, [], utcnow())
    AuditLogger().log(
        client["client_id"],
        client["user"],
        "oracle",
        "cloud:revoke",
        provider,
        "approved",
        "revoked",
        request.client.host if request.client else None,
    )
    return saved


@router.post("/cloud/providers/{provider}/sync")
def sync_cloud_provider(
    provider: str,
    request: Request,
    client: dict = Depends(require_scope("nodes:read")),
):
    try:
        adapter = get_adapter(provider)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    existing = get_store().get_cloud_provider(provider)
    config = existing.get("config") if existing else None
    if existing and existing.get("auth_state") == "revoked":
        config = {**(config or {}), "auth_state": "revoked"}
    result = adapter.sync(config)
    saved = get_store().upsert_cloud_provider(
        {
            "provider": adapter.provider,
            "display_name": adapter.display_name,
            "auth_state": result.auth_state,
            "account_id": result.account_id,
            "account_name": result.account_name,
            "capabilities": result.capabilities,
            "missing_permissions": result.missing_permissions,
            "quotas": result.quotas,
            "expenditure": result.expenditure,
            "error": result.error,
            "last_synced_at": result.synced_at if result.auth_state in ("connected", "insufficient_permissions") else None,
        }
    )
    if result.resources:
        get_store().replace_cloud_resources(provider, result.resources, result.synced_at)
    AuditLogger().log(
        client["client_id"],
        client["user"],
        "oracle",
        "cloud:sync",
        provider,
        "not_required",
        result.auth_state,
        request.client.host if request.client else None,
        {"resource_count": len(result.resources)},
    )
    return {"provider": saved, "resources_synced": len(result.resources)}


@router.post("/cloud/operations")
def run_cloud_operation(
    body: CloudOperationBody,
    request: Request,
    client: dict = Depends(get_current_client),
):
    try:
        adapter = get_adapter(body.provider)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if body.operation not in adapter.supported_operations:
        raise HTTPException(400, f"Unsupported operation '{body.operation}' for {body.provider}")
    is_sensitive = body.operation in SENSITIVE_CLOUD_OPERATIONS
    required = "deploy:execute" if is_sensitive else "nodes:read"
    if not ScopeValidator.has_scope(client["scopes"], required):
        raise HTTPException(403, f"Operation requires {required}")
    if is_sensitive and not body.confirmed:
        raise HTTPException(409, "Sensitive or billable cloud operation requires explicit confirmation")
    if is_sensitive and client["client_type"] == "external-brain":
        raise HTTPException(403, "External-brain clients cannot execute mutating cloud operations directly")
    existing = get_store().get_cloud_provider(body.provider)
    config = existing.get("config") if existing else None
    if body.operation in ("status", "discover", "dns_inspect", "tunnel_inspect"):
        result = adapter.sync(config)
        output = {
            "provider": body.provider,
            "operation": body.operation,
            "auth_state": result.auth_state,
            "resources": result.resources,
            "error": result.error,
        }
    else:
        try:
            output = adapter.execute_operation(body.operation, body.arguments, config)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    AuditLogger().log(
        client["client_id"],
        client["user"],
        "oracle",
        f"cloud:op:{body.operation}",
        body.provider,
        "approved" if is_sensitive else "not_required",
        "success",
        request.client.host if request.client else None,
    )
    return output
