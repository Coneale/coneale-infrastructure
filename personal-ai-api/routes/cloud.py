"""Centralized cloud provider inventory, CLI capability checks, and operations."""

from __future__ import annotations

from typing import Any
import os
from pathlib import Path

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


def _worker_provider_hint(
    provider: str, store, nodes: list[dict[str, Any]] | None = None
) -> tuple[str, str] | None:
    """Inspect online worker heartbeat metadata for provider CLI/token readiness."""
    for node in (nodes if nodes is not None else store.list_nodes()):
        if node.get("status") != "online":
            continue
        meta = node.get("metadata") or {}
        nid = node["node_id"]
        if provider == "cloudflare" and meta.get("cloudflare_token_configured"):
            return (
                "authorization_required",
                f"Worker {nid} has user-local Cloudflare token; configure scoped API token or Wrangler session for control-plane sync",
            )
        for item in meta.get("cli_capabilities") or []:
            if not isinstance(item, dict) or item.get("provider") != provider:
                continue
            st = item.get("status")
            if st == "operational":
                return "connected", f"CLI operational via worker {nid} ({item.get('installation_scope', 'execution_helper')})"
            if st == "workspace_required":
                return "configuration_required", item.get("detail") or f"CLI on worker {nid} requires workspace/project selection"
            if st == "service_inventory_unavailable":
                return "unavailable", item.get("detail") or f"CLI on worker {nid} service inventory probe failed"
            if st == "insufficient_permissions":
                return "insufficient_permissions", f"CLI on worker {nid} has insufficient permissions"
            if st == "unauthenticated":
                return "authorization_required", f"CLI installed on worker {nid} ({item.get('installation_scope', 'user_local')}) but unauthenticated"
    return None


def _ensure_provider_seeded(
    provider: str, nodes: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    store = get_store()
    existing = store.get_cloud_provider(provider)
    if existing and (existing.get("auth_state") == "revoked" or existing.get("last_synced_at")):
        return existing
    adapter = get_adapter(provider)
    config = existing.get("config") if existing else None
    state, detail = adapter.detect_auth_state(config)
    if state in ("not_connected", "not_configured", "authorization_required"):
        hint = _worker_provider_hint(provider, store, nodes=nodes)
        if hint and (state in ("not_connected", "not_configured") or hint[0] == "connected"):
            state, detail = hint
    target_error = None if state == "connected" else detail
    if (
        existing
        and existing.get("auth_state") == state
        and existing.get("error") == target_error
    ):
        return existing
    return store.upsert_cloud_provider(
        {
            "provider": adapter.provider,
            "display_name": adapter.display_name,
            "auth_state": state,
            "error": target_error,
            "expenditure": {"currency": "USD", "actual": "unknown", "estimated": "unknown"},
        }
    )


@router.get("/cloud/providers")
def list_cloud_providers(client: dict = Depends(require_scope("nodes:read"))):
    nodes = get_store().list_nodes()
    providers = [_ensure_provider_seeded(adapter.provider, nodes=nodes) for adapter in list_adapters()]
    return {"providers": providers, "count": len(providers)}


@router.get("/cloud/cli-status")
def get_cloud_cli_status(
    run_auth_check: bool = True,
    client: dict = Depends(require_scope("nodes:read")),
):
    control_plane_clis = [
        {**entry, "node_id": "control-plane", "availability_scope": entry.get("installation_scope", "system")}
        for entry in check_cli_capabilities(run_auth_check=run_auth_check)
    ]
    worker_clis: dict[str, list[dict[str, Any]]] = {}
    best_by_cli: dict[str, dict[str, Any]] = {entry["cli"]: entry for entry in control_plane_clis}
    rank = {"operational": 8, "insufficient_permissions": 7, "service_inventory_unavailable": 6, "workspace_required": 5, "unauthenticated": 4, "off_path": 3, "runtime_incompatible": 2, "unavailable": 1, "missing": 0}
    for node in get_store().list_nodes():
        if node.get("status") != "online":
            continue
        meta = node.get("metadata") or {}
        reported = meta.get("cli_capabilities") or []
        if not isinstance(reported, list) or not reported:
            continue
        nid = node["node_id"]
        normalized: list[dict[str, Any]] = []
        for row in reported:
            if not isinstance(row, dict) or not row.get("cli"):
                continue
            item = {
                **row,
                "node_id": nid,
                "availability_scope": row.get("installation_scope") or "execution_helper",
            }
            normalized.append(item)
            name = item["cli"]
            cur = best_by_cli.get(name)
            cur_rank = rank.get(cur.get("status", ""), 0) if cur else -1
            new_rank = rank.get(item.get("status", ""), 0)
            if cur is None or new_rank > cur_rank or (
                new_rank == cur_rank and new_rank > 0 and cur.get("node_id") == "control-plane"
            ):
                best_by_cli[name] = item
        if normalized:
            worker_clis[nid] = normalized
    clis = list(best_by_cli.values())
    return {
        "clis": clis,
        "count": len(clis),
        "control_plane_clis": control_plane_clis,
        "worker_clis": worker_clis,
    }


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
    store = get_store()
    nodes = store.list_nodes()
    providers = [_ensure_provider_seeded(adapter.provider, nodes=nodes) for adapter in list_adapters()]
    resources = store.list_cloud_resources(limit=500)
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
    if body.credential_path:
        central_dir = Path(os.environ.get("CONEALE_CLOUD_CREDENTIALS_DIR", "/etc/personal-ai/cloud")).resolve()
        credential = Path(body.credential_path).expanduser()
        try:
            parent = credential.parent.resolve(strict=True)
        except OSError as exc:
            raise HTTPException(400, "Credential directory is unavailable.") from exc
        if (
            not credential.is_absolute()
            or parent != central_dir
            or credential.is_symlink()
            or not credential.name
            or credential.name in (".", "..")
        ):
            raise HTTPException(400, "Credential path must be a regular file directly under the protected Oracle cloud directory.")
        config["credential_path"] = str(credential)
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
    if provider == "render" and hasattr(adapter, "execute_operation"):
        rec = adapter.execute_operation("recover", {}, config=config)
        if result.auth_state != "connected" and rec.get("status") == "workspace_required":
            result.auth_state = "configuration_required"
            result.error = (rec.get("cli_readiness") or {}).get("detail") or result.error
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
    if provider == "render" and hasattr(adapter, "execute_operation"):
        rec = adapter.execute_operation("recover", {}, config=config)
        if result.auth_state != "connected" and rec.get("status") == "workspace_required":
            result.auth_state = "configuration_required"
            result.error = (rec.get("cli_readiness") or {}).get("detail") or result.error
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
