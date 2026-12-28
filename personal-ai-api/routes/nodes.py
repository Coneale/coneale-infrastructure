"""Authenticated node inventory and outbound node enrollment/heartbeat routes."""

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from control_plane.audit.logger import AuditLogger
from control_plane.storage import get_store
from control_plane.execution_placement import (
    is_control_plane_node,
    placement_info,
    PLACEMENT_ERROR,
    online_execution_nodes,
    NO_WORKERS,
    explain_worker_placement,
)

from ..auth.middleware import require_scope

router = APIRouter()


class NodeRegistrationBody(BaseModel):
    node_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    hostname: str = Field(default="unknown", max_length=255)
    architecture: str = Field(default="unknown", max_length=80)
    ram_mb: int = Field(default=0, ge=0, le=1048576)
    tier: str = Field(default="worker", max_length=80)
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    tailscale_ip: str | None = Field(default=None, max_length=64)
    ephemeral: bool = False
    ttl_seconds: int | None = Field(default=None, ge=300, le=86400)
    allowed_modes: list[Literal["AUTOMATIC", "BROWSER_ONLY", "FULL_DESKTOP"]] = Field(
        default_factory=lambda: ["AUTOMATIC", "BROWSER_ONLY", "FULL_DESKTOP"]
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def limit_metadata(self):
        if len(json.dumps(self.metadata, default=str)) > 16384:
            raise ValueError("node metadata exceeds 16 KiB")
        return self


class TaskResultBody(BaseModel):
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def limit_result(self):
        if len(json.dumps(self.result, default=str)) > 524288:
            raise ValueError("task result exceeds 512 KiB")
        return self


class TaskLogChunk(BaseModel):
    stream: str = Field(default="stdout", pattern=r"^(stdout|stderr)$")
    chunk: str = Field(max_length=16384)


class TaskProgressBody(BaseModel):
    progress_percent: int | None = Field(default=None, ge=0, le=100)
    progress_message: str | None = Field(default=None, max_length=500)
    logs: list[TaskLogChunk] = Field(default_factory=list, max_length=64)


def _node_token(node_id: str, authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Node bearer token required")
    token = authorization[7:].strip()
    if not get_store().verify_node_token(node_id, token):
        raise HTTPException(401, "Invalid node credential")
    return token


@router.get("/nodes")
def list_nodes(client: dict = Depends(require_scope("nodes:read"))):
    from control_plane.cloud.lightning import overlay
    nodes = [{**n, **placement_info(n)} for n in overlay(get_store().list_nodes(),get_store())]
    online = online_execution_nodes(nodes)
    from control_plane.ssh_nodes import inventory
    ssh = inventory(get_store())
    if "nodes:admin" not in client["scopes"]:
        ssh = [r for r in ssh if client["client_id"] in r["allowed_client_ids"]]
    return {"nodes": nodes, "ssh_nodes": ssh, "online_execution_nodes": [n["node_id"] for n in online],
            "execution_status": "ready" if online else "no_execution_nodes_online",
            "message": None if online else NO_WORKERS}


@router.get("/nodes/{node_id}/lifecycle")
def managed_lifecycle(node_id: str, client: dict=Depends(require_scope("nodes:read"))):
    from control_plane.cloud.lightning import manager,NODE
    m=manager(get_store())
    if node_id!=NODE or m is None:raise HTTPException(404,"Managed lifecycle not configured")
    return m.view()


@router.get("/nodes/{node_id}/metrics")
def get_node_metrics(
    node_id: str,
    window: Literal["1h", "6h", "24h", "7d"] = "1h",
    client: dict = Depends(require_scope("nodes:read")),
):
    store = get_store()
    node = next((item for item in store.list_nodes() if item.get("node_id") == node_id), None)
    if not node:
        raise HTTPException(404, "Node not found")
    seconds = {"1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}[window]
    since = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    samples = store.list_node_metrics(node_id, since=since, limit=2000)
    intervals = []
    for previous, current in zip(samples, samples[1:]):
        try:
            delta = (
                datetime.fromisoformat(current["recorded_at"])
                - datetime.fromisoformat(previous["recorded_at"])
            ).total_seconds()
            if delta > 0:
                intervals.append(delta)
        except (KeyError, TypeError, ValueError):
            continue
    observed_interval = round(sum(intervals) / len(intervals), 1) if intervals else None
    return {
        "node_id": node_id,
        "window": window,
        "sample_interval_seconds": observed_interval,
        "sample_count": len(samples),
        "metrics": samples,
        "telemetry_available": bool(samples),
        "message": None if samples else "No telemetry samples have been received for this node in the selected window.",
    }


@router.get("/nodes/placement-preview")
def placement_preview(
    target_node: str = "auto",
    required_capabilities: str | None = None,
    required_tools: str | None = None,
    preferred_node: str | None = None,
    architecture: str | None = None,
    os_name: str | None = None,
    min_ram_mb: int = 0,
    min_storage_mb: int = 0,
    require_browser: bool = False,
    require_desktop: bool = False,
    client: dict = Depends(require_scope("nodes:read")),
):
    caps = [c.strip() for c in (required_capabilities or "").split(",") if c.strip()]
    tools = [t.strip() for t in (required_tools or "").split(",") if t.strip()]
    return explain_worker_placement(
        get_store().list_nodes(),
        target_node=target_node,
        required_capabilities=caps,
        required_tools=tools,
        preferred_node=preferred_node,
        architecture=architecture,
        os_name=os_name,
        min_ram_mb=max(0, int(min_ram_mb)),
        min_storage_mb=max(0, int(min_storage_mb)),
        require_browser=require_browser,
        require_desktop=require_desktop,
    )


@router.get("/diagnostics")
def control_plane_diagnostics(client: dict = Depends(require_scope("nodes:read"))):
    """Return structured, non-secret diagnostics across workers, CLIs, providers, and tasks."""
    store = get_store()
    nodes = store.list_nodes()
    providers = store.list_cloud_providers()
    recent_tasks = store.list_tasks(limit=40)
    findings: list[dict[str, Any]] = []

    for node in nodes:
        nid = node["node_id"]
        meta = node.get("metadata") or {}
        if node.get("status") != "online":
            findings.append({
                "category": "worker_offline",
                "component": nid,
                "severity": "warn" if nid != "pi5" else "warning",
                "detail": f"Worker '{nid}' is offline (last heartbeat {node.get('last_seen') or 'never'})",
            })
        if meta.get("low_disk_warning"):
            findings.append({
                "category": "insufficient_resources",
                "component": nid,
                "severity": "warning",
                "detail": f"Worker '{nid}' reported low root storage ({meta.get('storage_available_mb')} MiB free)",
            })
        for cli in meta.get("cli_capabilities") or []:
            if not isinstance(cli, dict):
                continue
            st = cli.get("status")
            if st == "runtime_incompatible":
                findings.append({
                    "category": "runtime_incompatible",
                    "component": f"{nid}:{cli.get('cli')}",
                    "severity": "warning",
                    "detail": cli.get("detail") or f"{cli.get('cli')} runtime incompatible on {nid}",
                })
            elif st == "insufficient_permissions":
                findings.append({
                    "category": "insufficient_permissions",
                    "component": f"{nid}:{cli.get('cli')}",
                    "severity": "warning",
                    "detail": cli.get("detail") or f"{cli.get('cli')} lacks required permissions",
                })

    for prov in providers:
        st = prov.get("auth_state")
        if st in {"authorization_required", "expired", "insufficient_permissions", "unavailable"}:
            findings.append({
                "category": "provider_auth_required" if st in {"authorization_required", "expired"} else ("insufficient_permissions" if st == "insufficient_permissions" else "integration_degraded"),
                "component": f"cloud:{prov['provider']}",
                "severity": "warning",
                "detail": prov.get("error") or f"{prov['provider']} is {st}",
            })

    for task in recent_tasks:
        st = task.get("status")
        if st in {"failed", "timed_out", "interrupted"}:
            findings.append({
                "category": "request_timed_out" if st == "timed_out" else "task_failure",
                "component": f"{task.get('target_node')}:{task.get('operation')}",
                "correlation_id": task.get("task_id"),
                "severity": "error",
                "detail": task.get("error") or f"Task ended in state {st}",
            })

    online_workers = [n["node_id"] for n in online_execution_nodes(nodes)]
    return {
        "control_plane": "oracle",
        "workers_online": online_workers,
        "workers_total": len([n for n in nodes if not is_control_plane_node(n)]),
        "finding_count": len(findings),
        "findings": findings[:50],
    }


@router.get("/audit")
def list_audit_events(limit: int = 40, client: dict = Depends(require_scope("nodes:admin"))):
    limit = max(1, min(int(limit), 100))
    with get_store().connect() as db:
        rows = db.execute(
            "SELECT event_id, timestamp, client_id, user_identity, target_node, operation, "
            "target_resource AS resource, approval_status, result AS outcome "
            "FROM audit_events ORDER BY seq DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"events": [dict(r) for r in rows], "count": len(rows)}


@router.get("/nodes/{node_id}")
def get_node(node_id: str, client: dict = Depends(require_scope("nodes:read"))):
    node = get_store().get_node(node_id)
    if not node:
        raise HTTPException(404, "Node not registered")
    from control_plane.cloud.lightning import overlay
    node = overlay([node],get_store())[0]
    return {**node, **placement_info(node)}


@router.delete("/nodes/{node_id}", deprecated=True)
@router.post("/nodes/{node_id}/revoke")
def revoke_node(
    node_id: str, request: Request, client: dict = Depends(require_scope("nodes:admin"))
):
    try:
        found = get_store().revoke_node(node_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "Node not registered")
    AuditLogger().log(
        client["client_id"],
        client["user"],
        node_id,
        "nodes:revoke",
        node_id,
        "not_required",
        "success",
        request.client.host if request.client else None,
    )
    return {"node_id": node_id, "status": "revoked"}


class NodeRemovalBody(BaseModel):
    confirm_node_id: str


@router.post("/nodes/{node_id}/remove")
def permanently_remove_node(node_id: str, body: NodeRemovalBody, request: Request,
                            client: dict = Depends(require_scope("nodes:admin"))):
    if body.confirm_node_id != node_id:
        raise HTTPException(400, "Type the exact node ID to confirm permanent registry removal")
    try:
        found = get_store().remove_node(node_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "Node not registered")
    AuditLogger(store=get_store()).log(client["client_id"], client["user"], node_id,
        "nodes:remove", node_id, "not_required", "success",
        request.client.host if request.client else None,
        {"device_unchanged": True, "historical_tasks_retained": True})
    return {"node_id": node_id, "status": "removed", "device_unchanged": True}


@router.post("/nodes/register")
def register_node(
    body: NodeRegistrationBody,
    request: Request,
    x_node_enrollment_token: str | None = Header(default=None),
):
    expected = os.environ.get("PAI_NODE_ENROLLMENT_TOKEN", "")
    if (
        not expected
        or not x_node_enrollment_token
        or not secrets.compare_digest(expected, x_node_enrollment_token)
    ):
        raise HTTPException(401, "Invalid node enrollment credential")
    if is_control_plane_node(body.model_dump()):
        raise HTTPException(403, PLACEMENT_ERROR)
    store = get_store()
    node_token = "pai_node_" + secrets.token_urlsafe(40)
    store.register_node(body.model_dump(), node_token=node_token)
    registered = store.get_node(body.node_id) or {}
    AuditLogger(store=store).log(
        "node-enrollment",
        body.node_id,
        body.node_id,
        "nodes:register",
        body.node_id,
        "not_required",
        "success",
        request.client.host if request.client else None,
    )
    return {
        "node_id": body.node_id,
        "node_token": node_token,
        "ephemeral": bool(registered.get("ephemeral")),
        "expires_at": registered.get("expires_at"),
        "allowed_modes": registered.get("allowed_modes", body.allowed_modes),
        "message": "Store this token securely; it is only returned once.",
    }


@router.post("/nodes/temporary-enroll")
def temporary_enroll_node(
    body: NodeRegistrationBody,
    request: Request,
    client: dict = Depends(require_scope("nodes:admin")),
):
    """Owner-admin short-lived temporary laptop enrollment without persistent services."""
    if is_control_plane_node(body.model_dump()):
        raise HTTPException(403, PLACEMENT_ERROR)
    payload = body.model_dump()
    payload["ephemeral"] = True
    payload["ttl_seconds"] = body.ttl_seconds or 3600
    payload["tier"] = "temporary_worker"
    store = get_store()
    node_token = "pai_node_" + secrets.token_urlsafe(40)
    store.register_node(payload, node_token=node_token)
    registered = store.get_node(body.node_id) or {}
    AuditLogger(store=store).log(
        client["client_id"],
        client["user"],
        body.node_id,
        "nodes:temporary_enroll",
        body.node_id,
        "not_required",
        "success",
        request.client.host if request.client else None,
        {"expires_at": registered.get("expires_at"), "allowed_modes": registered.get("allowed_modes")},
    )
    return {
        "node_id": body.node_id,
        "node_token": node_token,
        "ephemeral": True,
        "expires_at": registered.get("expires_at"),
        "allowed_modes": registered.get("allowed_modes", payload["allowed_modes"]),
        "message": "Foreground temporary worker credential; expires automatically and revokes on exit.",
    }


@router.post("/nodes/{node_id}/heartbeat")
def node_heartbeat(
    node_id: str,
    metadata: dict[str, Any],
    authorization: str | None = Header(default=None),
):
    _node_token(node_id, authorization)
    if len(json.dumps(metadata, default=str)) > 16384:
        raise HTTPException(413, "heartbeat metadata exceeds 16 KiB")
    if not get_store().heartbeat(node_id, metadata):
        raise HTTPException(404, "Node not registered")
    return {"status": "ok", "node_id": node_id}


@router.post("/nodes/{node_id}/tasks/next")
def claim_node_task(node_id: str, authorization: str | None = Header(default=None)):
    _node_token(node_id, authorization)
    if is_control_plane_node(get_store().get_node(node_id)):
        raise HTTPException(403, PLACEMENT_ERROR)
    from control_plane.cloud.lightning import may_claim
    if not may_claim(get_store(),node_id):return {"task":None}
    task = get_store().claim_next_task(node_id)
    if task and task["operation"] in {"admin_exec", "package_manage", "remote_ssh_admin"}:
        from control_plane.worker_admin import signed_ticket
        try:
            task["worker_admin_ticket"] = signed_ticket(task)
        except ValueError as exc:
            msg = str(exc)
            low = msg.lower()
            if "expired" in low:
                reason = "approval_expired"
            elif "digest" in low or "match" in low:
                reason = "approval_digest_mismatch"
            else:
                reason = "worker_admin_signer_unavailable"
                msg = "Worker administration signer not provisioned or unavailable"
            get_store().finish_task(task["task_id"], {"returncode": 126, "failure_reason": reason}, msg)
            return {"task": None}
        except Exception:
            get_store().finish_task(
                task["task_id"],
                {"returncode": 126, "failure_reason": "worker_admin_signer_unavailable"},
                "Worker administration signer not provisioned or unavailable",
            )
            return {"task": None}
    return {"task": task}


@router.post("/nodes/{node_id}/tasks/{task_id}/progress")
def report_task_progress(
    node_id: str,
    task_id: str,
    body: TaskProgressBody,
    authorization: str | None = Header(default=None),
):
    _node_token(node_id, authorization)
    logs = [entry.model_dump() for entry in body.logs]
    state = get_store().update_task_progress(
        task_id,
        node_id,
        progress_percent=body.progress_percent,
        progress_message=body.progress_message,
        logs=logs,
    )
    if not state:
        raise HTTPException(409, "Task is not active on this node")
    return state


@router.post("/nodes/{node_id}/tasks/{task_id}/result")
def report_task_result(
    node_id: str,
    task_id: str,
    body: TaskResultBody,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _node_token(node_id, authorization)
    task = get_store().get_task(task_id)
    if not task or task["target_node"] != node_id:
        raise HTTPException(404, "Task not found for this node")
    if task["status"] not in ("running", "cancelling"):
        raise HTTPException(409, "Task is not running")
    result = body.result
    error = body.error
    if not get_store().finish_task(task_id, result, error):
        raise HTTPException(409, "Task result could not be recorded")
    AuditLogger().log(
        task["client_id"],
        task["user_identity"],
        node_id,
        task["operation"],
        task["payload"].get("resource", ""),
        "approved"
        if task["approved"]
        else ("not_required" if not task["requires_approval"] else "pending"),
        "failed"
        if error or result.get("returncode", 0) not in (0, None)
        else "success",
        request.client.host if request.client else None,
        {
            "task_id": task_id,
            "returncode": result.get("returncode"),
            "stdout_bytes": len(str(result.get("stdout", "")).encode("utf-8")),
            "stderr_bytes": len(str(result.get("stderr", "")).encode("utf-8")),
            "error_present": bool(error),
        },
    )
    return {"status": "recorded", "task": get_store().get_task(task_id)}
