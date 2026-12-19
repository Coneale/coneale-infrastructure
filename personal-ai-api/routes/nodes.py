"""Authenticated node inventory and outbound node enrollment/heartbeat routes."""

import json
import os
import secrets
import shutil
import subprocess
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from control_plane.audit.logger import AuditLogger
from control_plane.device_access import parse_tailscale_status, validate_device_policy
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
    store = get_store()
    nodes = []
    for node in store.list_nodes():
        policy = store.get_node_access_policy(node["node_id"]) or {
            "access_level": "blocked", "device_role": "unassigned", "execution_enabled": False, "privilege_profile": "none"
        }
        node_view = {**node, "access_policy": policy}
        nodes.append({**node_view, **placement_info(node_view)})
    online = online_execution_nodes(nodes)
    return {"nodes": nodes, "online_execution_nodes": [n["node_id"] for n in online],
            "execution_status": "ready" if online else "no_execution_nodes_online",
            "message": None if online else NO_WORKERS}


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
    policy = get_store().get_node_access_policy(node_id) or {
        "access_level": "blocked", "device_role": "unassigned", "execution_enabled": False, "privilege_profile": "none"
    }
    return {**node, **placement_info(node), "access_policy": policy}


@router.delete("/nodes/{node_id}")
def revoke_node(
    node_id: str, request: Request, client: dict = Depends(require_scope("nodes:admin"))
):
    if not get_store().revoke_node(node_id):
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
    from control_plane.device_access import execution_decision
    if not execution_decision(get_store().get_node_access_policy(node_id))[0]:
        raise HTTPException(403, "Node is not assigned as an execution node by owner policy")
    if is_control_plane_node(get_store().get_node(node_id)):
        raise HTTPException(403, PLACEMENT_ERROR)
    task = get_store().claim_next_task(node_id)
    if task:
        from control_plane.device_access import access_decision, capability_decision
        op=task["operation"]; policy=get_store().get_node_access_policy(node_id)
        if op in {"admin_exec"}:
            permitted,why=access_decision(policy,privileged=True)
        elif op in {"package_manage","service_restart"}:
            permitted,why=capability_decision(policy,op)
        else:
            permitted,why=access_decision(policy,privileged=False)
        if op=="remote_ssh_admin":
            remote=get_store().get_remote_access_policy(str((task.get("payload") or {}).get("target") or ""))
            permitted,why=access_decision(remote,privileged=bool((task.get("payload") or {}).get("privileged",True)))
        if not permitted:
            get_store().finish_task(task["task_id"],{"returncode":126,"failure_reason":"device_policy_revoked"},f"Owner device policy denied execution: {why}")
            return None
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


class DevicePolicyBody(BaseModel):
    access_level: Literal["blocked", "restricted", "full"]
    device_role: Literal["unassigned", "execution", "project", "restricted_device", "control_plane"] = "unassigned"
    execution_enabled: bool = False
    privilege_profile: Literal["none", "limited", "full"] = "none"


class ManualDeviceBody(BaseModel):
    target_name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    hostname: str = Field(min_length=1, max_length=255)
    host: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9][A-Za-z0-9.:-]*$")
    port: int = Field(default=22, ge=1, le=65535)


@router.get("/device-access/devices")
def list_device_access_policies(client: dict = Depends(require_scope("nodes:read"))):
    return {"devices": get_store().list_device_policies()}


@router.post("/device-access/refresh")
def refresh_tailnet_inventory(client: dict = Depends(require_scope("nodes:admin"))):
    executable = shutil.which("tailscale")
    if not executable:
        raise HTTPException(503, "Tailscale CLI is unavailable on the control plane")
    try:
        result = subprocess.run([executable, "status", "--json"], capture_output=True, text=True,
                                timeout=8, check=True, env={"PATH": "/usr/bin:/bin", "LANG": "C"})
        payload = json.loads(result.stdout)
        devices = parse_tailscale_status(payload)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(503, f"Tailnet inventory refresh failed: {type(exc).__name__}") from exc
    store = get_store()
    for device in devices:
        store.upsert_device_inventory(device)
    return {"discovered": len(devices), "devices": store.list_device_policies(), "status": "refreshed"}


@router.put("/device-access/devices/{device_id}/policy")
def update_device_access_policy(device_id: str, body: DevicePolicyBody, request: Request,
                                client: dict = Depends(require_scope("nodes:admin"))):
    if not (device_id.startswith("ts_") or device_id.startswith("node:") or device_id.startswith("remote:")):
        raise HTTPException(400, "Invalid device identifier")
    try:
        policy = validate_device_policy(body.model_dump())
        updated = get_store().set_device_policy(device_id, policy, client.get("user", "owner"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not updated:
        raise HTTPException(404, "Device not found; refresh inventory or register the external target first")
    AuditLogger().log(client["client_id"], client["user"], device_id, "device_access:update", device_id,
                      "not_required", "success", request.client.host if request.client else None)
    return {"device": updated}


@router.post("/device-access/remotes", status_code=201)
def register_external_device(body: ManualDeviceBody, request: Request,
                             client: dict = Depends(require_scope("nodes:admin"))):
    from control_plane.execution_placement import CONTROL_PLANE_HOSTS
    blocked_names = {"oracle", "oci-hermes", "hermes-network-vnic"}
    candidates = {body.target_name.strip().lower(), body.hostname.strip().lower(), body.host.strip().lower().rstrip(".")}
    if candidates.intersection(set(CONTROL_PLANE_HOSTS) | blocked_names):
        raise HTTPException(403, "The Oracle control plane is permanently blocked from remote access")
    store = get_store()
    device_id = store.upsert_manual_device(body.target_name, body.hostname, body.host, body.port)
    AuditLogger().log(client["client_id"], client["user"], device_id, "device_access:register_external", body.target_name,
                      "not_required", "success", request.client.host if request.client else None)
    return {"device": store.get_device_policy(device_id)}
