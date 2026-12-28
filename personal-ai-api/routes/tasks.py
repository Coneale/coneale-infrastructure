"""Task submission, approval, and status endpoints."""

import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from control_plane.audit.logger import AuditLogger
from control_plane.authorization.scopes import (
    ScopeValidator,
    is_trusted_execution_client,
)
from control_plane.config import default_task_timeout_seconds, max_task_timeout_seconds
from control_plane.storage import get_store
from control_plane.approval_policy import approval_level
from control_plane.owner_maintenance import (
    APPROVED_STATUS, OPERATION, SWAP_OPERATIONS, owner_message, validate_request,
)
from control_plane.execution_placement import (
    is_control_plane_node,
    is_control_plane_node_id,
    PLACEMENT_ERROR,
    online_execution_nodes,
    NO_WORKERS,
    explain_worker_placement,
)

from ..auth.middleware import get_current_client, require_scope

router = APIRouter()
APPROVAL_TTL = timedelta(minutes=15)
_SECRET_KEY = re.compile(r"(?:password|passphrase|secret|token|api[_-]?key|private[_-]?key|credential)", re.I)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(?:password|passphrase|secret|token|api[_-]?key|private[_-]?key|credential)\s*[:=]\s*[^\s,;]+"
    r"|--(?:password|passphrase|secret|token|api-key|private-key)\s+[^\s,;]+"
    r"|bearer\s+[A-Za-z0-9._~+/=-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def _contains_secret_key(value: Any) -> bool:
    """Reject credentials anywhere in a payload shown to the owner for approval."""
    if isinstance(value, dict):
        return any(
            _SECRET_KEY.search(str(key)) or _contains_secret_key(nested)
            for key, nested in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_secret_key(item) for item in value)
    return False


class TaskCreate(BaseModel):
    target_node: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    operation: str = Field(min_length=1, max_length=80)
    payload: dict[str, Any] = Field(default_factory=dict)
    required_scope: str | None = None
    reason: str | None = Field(default=None, max_length=300)
    expected_consequences: str | None = Field(default=None, max_length=300)
    timeout_seconds: int | None = Field(default=None, ge=1, le=86400)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    idempotent: bool = False
    max_attempts: int = Field(default=1, ge=1, le=5)
    retry_backoff_seconds: int = Field(default=5, ge=1, le=300)
    allow_offline_queue: bool = False
    required_capabilities: list[str] = Field(default_factory=list, max_length=16)
    required_tools: list[str] = Field(default_factory=list, max_length=16)
    preferred_node: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def limit_payload(self):
        if len(json.dumps(self.payload, default=str)) > 32768:
            raise ValueError("task payload exceeds 32 KiB")
        return self


def _required_scope(operation: str, requested: str | None) -> str:
    mapping = {
        "file_transfer": "files:read",
        "node_lifecycle": "services:manage",
        "exec": "terminal:execute",
        "shell": "terminal:execute",
        "service_status": "nodes:read",
        "service_restart": "services:manage",
        "package_manage": "services:manage",
        "admin_exec": "services:manage",
        "remote_ssh_admin": "services:manage",
        OPERATION: "deploy:execute",
    }
    required = mapping.get(operation)
    if not required:
        raise HTTPException(400, f"Unsupported operation: {operation}")
    if requested and requested != required:
        raise HTTPException(400, "required_scope does not match operation policy")
    return required


def _approval_metadata(task: dict) -> dict:
    """Present an owner action without asserting that a notification was delivered."""
    if task.get("status") == "owner_action_required" and task.get("operation") == OPERATION:
        return {**task, "owner_action_required": True, "approval_message": owner_message(task)}
    if task.get("status") != "approval_required":
        return task
    task = dict(task)
    task["approval_level"] = approval_level(task)
    try:
        created = datetime.fromisoformat(task["created_at"])
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        task["approval_expires_at"] = (created + APPROVAL_TTL).astimezone(timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError):
        task["approval_expires_at"] = None
    task["owner_action_required"] = False
    task["approval_message"] = (
        "Owner approval required. The existing Telegram bot sends one review message "
        "with Approve and Reject buttons. No authenticator code or browser step is required."
    )
    return task


@router.post("/tasks", status_code=202)
def submit_task(
    body: TaskCreate, request: Request, client: dict = Depends(get_current_client)
):
    required = _required_scope(body.operation, None if body.operation == "file_transfer" else body.required_scope)
    if body.operation == "file_transfer":
        from integrations.files.transfers import validate_request as validate_transfer_request
        try:
            validate_transfer_request(body.payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.payload.get("direction") == "upload":
            required = "files:write"
    if body.operation == "file_transfer" and body.payload.get("action") != "begin" and required == "files:read" and "files:read" not in client["scopes"]:
        required = "files:write"
    if body.operation == "file_transfer" and body.required_scope and body.required_scope != required:
        raise HTTPException(400, "required_scope does not match transfer direction")
    if not ScopeValidator.has_scope(client["scopes"], required):
        raise HTTPException(403, f"Operation requires {required}")
    resolved_target = body.target_node
    if body.operation == OPERATION:
        if resolved_target == "auto":
            raise HTTPException(400, "owner_maintenance must explicitly target 'oracle'")
        try:
            validate_request(resolved_target, body.payload)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        task_id = "task_" + secrets.token_hex(12)
        needs_approval = True
        trusted_execution = False
    else:
        if resolved_target == "auto":
            decision = explain_worker_placement(
                get_store().list_nodes(),
                target_node="auto",
                required_capabilities=body.required_capabilities,
                required_tools=body.required_tools,
                preferred_node=body.preferred_node,
            )
            if not decision["selected_node"]:
                raise HTTPException(
                    409,
                    {
                        "reason_code": decision["reason_code"],
                        "message": decision["explanation"],
                        "missing_requirements": decision["missing_requirements"],
                        "rejected_workers": decision["rejected_workers"],
                    },
                )
            resolved_target = decision["selected_node"]
        if is_control_plane_node_id(resolved_target):
            raise HTTPException(403, PLACEMENT_ERROR)
        node = get_store().get_node(resolved_target)
        if is_control_plane_node(node):
            raise HTTPException(403, PLACEMENT_ERROR)
        if not node:
            raise HTTPException(404, f"Target node '{resolved_target}' is not registered")
        if resolved_target == "lightning-01":
            from control_plane.cloud.lightning import manager
            managed = manager(get_store())
            if managed is None: raise HTTPException(409,"Lightning lifecycle is not configured")
            if body.operation == "node_lifecycle":
                if set(body.payload)!={"action"} or body.payload["action"] not in {"start","stop"}:raise HTTPException(400,"Lifecycle accepts only action=start or action=stop")
            else:
                duration=body.timeout_seconds or body.payload.get("timeout_seconds",body.payload.get("timeout",default_task_timeout_seconds()))
                if type(duration) is not int or duration<1 or duration>max_task_timeout_seconds():raise HTTPException(400,"Invalid managed task duration")
                issue=managed.admission(duration)
                if issue:raise HTTPException(409,{"reason_code":issue,"message":"Lightning cannot accept this workload under the free-only policy"})
        elif body.operation == "node_lifecycle":raise HTTPException(400,"This lifecycle adapter manages lightning-01 only")
        node_online = node.get("status") == "online"
        if not node_online and not body.allow_offline_queue and resolved_target != "lightning-01":
            eligible = online_execution_nodes(get_store().list_nodes())
            raise HTTPException(409, NO_WORKERS if not eligible else f"Execution node '{resolved_target}' is offline. Discover an online worker before submitting a task.")
        temp_remote_policy = None
        if body.operation in {"admin_exec", "package_manage", "remote_ssh_admin"}:
            from control_plane.worker_admin import validate_operation,signer_ready
            if not ScopeValidator.has_scope(client["scopes"],"terminal:execute"):
                raise HTTPException(403,"Worker administration also requires terminal:execute")
            if body.operation == "remote_ssh_admin":
                from control_plane.remote_ssh import load_temporary_access_policy

                from control_plane.ssh_nodes import enforce
                try:
                    enforce(get_store(), body.payload.get("target"), client["client_id"], body.payload)
                except PermissionError as exc:
                    raise HTTPException(403, str(exc)) from exc
                temp_remote_policy = load_temporary_access_policy(
                    target_name=body.payload.get("target") if isinstance(body.payload, dict) else None,
                    node_id=resolved_target,
                    client_id=client["client_id"],
                    user_identity=client["user"],
                )
            try:
                validate_operation(body.operation, body.payload, temporary_policy=temp_remote_policy)
            except ValueError as exc:
                raise HTTPException(400,str(exc)) from exc
            if not signer_ready() or node.get("metadata",{}).get("worker_admin_ready") is not True:
                raise HTTPException(409,"Privileged worker administration is not provisioned; install the reviewed owner-managed signer and worker helper first")
        task_id = "task_" + secrets.token_hex(12)
        trusted_execution = is_trusted_execution_client(client)
        if trusted_execution:
            needs_approval = ScopeValidator.trusted_execution_requires_approval(
                body.operation, body.payload
            )
        else:
            needs_approval = ScopeValidator.requires_explicit_approval(
                body.operation
            ) or ScopeValidator.requires_payload_approval(body.operation, body.payload)
            if client["client_type"] == "external-brain" and body.operation in {"exec", "shell"}:
                # Preserve the existing external-client policy: only fixed, read-only
                # probes avoid owner approval unless this exact OAuth identity is
                # explicitly trusted in the root-managed owner policy.
                argv = body.payload.get("argv")
                readonly_probes = (
                    ["hostname"], ["uptime"], ["uname", "-m"], ["free", "-m"],
                    ["df", "-h"], ["lsblk", "-o", "NAME,SIZE,TYPE,MOUNTPOINTS"],
                )
                if (
                    body.operation == "shell"
                    or argv not in readonly_probes
                    or set(body.payload) - {"argv", "timeout"}
                ):
                    needs_approval = True
        if body.operation == "node_lifecycle":needs_approval=True;trusted_execution=False
        temporary_policy_id = ""
        if body.operation == "remote_ssh_admin" and temp_remote_policy and temp_remote_policy.get("skip_per_command_approval"):
            needs_approval = False
            trusted_execution = True
            temporary_policy_id = str(temp_remote_policy["policy_id"])
        elif body.operation in {"admin_exec", "package_manage", "remote_ssh_admin"}:
            # The owner-trusted execution optimization never skips this gate.
            needs_approval=True
            trusted_execution=False
        if "windows" in node.get("capabilities", []):
            if body.operation not in {"exec", "shell"}:
                raise HTTPException(400, "Unsupported Windows operation")
            needs_approval = True
            trusted_execution = False
    if body.operation == "file_transfer":
        # Never accept caller-provided identity, node binding or effective scopes.
        body.payload = {"request": body.payload,
                        "principal": json.dumps([client["client_id"], client["user"], resolved_target], separators=(",", ":")),
                        "scopes": [s for s in client["scopes"] if s in {"files:read", "files:write"}]}
    reason = (body.reason or "").strip()
    consequences = (body.expected_consequences or "").strip()
    if needs_approval:
        if len(json.dumps(body.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 1500:
            raise HTTPException(413, "Approval payload is too large for safe single-message review; split the request")
        if len(client["client_id"]) > 160 or len(client["user"]) > 160:
            raise HTTPException(413, "Requester identity is too long for safe approval-message review")
        if _contains_secret_key(body.payload):
            raise HTTPException(400, "Approval payload must reference managed secrets, not contain credentials")
        payload_text = json.dumps(body.payload, ensure_ascii=False)
        if _SECRET_ASSIGNMENT.search(payload_text) or _SECRET_ASSIGNMENT.search(reason) or _SECRET_ASSIGNMENT.search(consequences):
            raise HTTPException(400, "Approval payload must reference managed secrets, not contain credentials")
        if not reason:
            if body.operation == OPERATION and body.payload.get("action") == "deploy_coneale_tasks":
                reason = (
                    "Deploy the reviewed Coneale Tasks release "
                    f"{body.payload['revision']} from native-preview run "
                    f"{body.payload['workflow_run_id']} using artifact "
                    f"{body.payload['artifact']} with SHA-256 "
                    f"{body.payload['artifact_sha256']}"
                )
            elif body.operation == OPERATION and body.payload.get("action") == "deploy_beeper_cli_executor":
                reason = (
                    "Deploy only the Beeper CLI executor from exact reviewed Coneale main release "
                    f"{body.payload['release']} to the existing Oracle Beeper VM"
                )
            elif body.operation == OPERATION and body.payload.get("action") in SWAP_OPERATIONS:
                operation = SWAP_OPERATIONS[body.payload["action"]]
                reason = f"{operation.capitalize()} the dedicated Oracle swapfile using exact release {body.payload['release']}"
            else:
                reason = f"Client {client['client_id']} requested {body.operation} on {body.target_node}; no more specific reason was supplied."
        if not consequences:
            if body.operation in {"exec", "shell"}:
                consequences = "Executes the exact reviewed command on the selected worker; it may change files or system state."
            elif body.operation == "service_restart":
                consequences = "Restarts the named service and may briefly interrupt applications that depend on it."
            elif body.operation == OPERATION and body.payload.get("action") == "deploy_coneale_tasks":
                consequences = (
                    "Updates only the existing Coneale Tasks application on its separate Oracle VM. "
                    "The installer creates a verified SQLite backup and automatically restores the previous "
                    "application release if startup, OAuth discovery, MCP authentication, revision, or database checks fail."
                )
            elif body.operation == OPERATION and body.payload.get("action") == "deploy_beeper_cli_executor":
                consequences = (
                    "Replaces only /usr/local/libexec/coneale-beeper-cli-executor on the existing Oracle Beeper VM. "
                    "It preserves the authenticated Beeper profile and operation database, creates a protected backup, "
                    "checks the exact source checksum, performs a read-only account-list probe, and restores the prior executor if verification fails."
                )
            elif body.operation == OPERATION and body.payload.get("action") in SWAP_OPERATIONS:
                operation = SWAP_OPERATIONS[body.payload["action"]]
                consequences = (
                    "Adds 4 GiB of swap on /var/oled and backs up fstab. Existing swap remains active."
                    if operation == "activate" else
                    "Removes the dedicated extension swap and its fstab entry after checking that it has no resident pages."
                )
            elif body.operation == OPERATION:
                consequences = "Applies the exact reviewed release to the Oracle control plane; service interruption is possible and health checks determine rollback."
            else:
                consequences = f"Runs the requested {body.operation} operation on {body.target_node}; effects depend on the reviewed payload."
    max_timeout = max_task_timeout_seconds()
    payload_timeout = None
    if isinstance(body.payload, dict):
        raw_t = body.payload.get("timeout")
        raw_ts = body.payload.get("timeout_seconds")
        if raw_t is not None and raw_ts is not None and raw_t != raw_ts:
            raise HTTPException(400, "Conflicting payload.timeout and payload.timeout_seconds")
        payload_timeout = raw_ts if raw_ts is not None else raw_t
    if payload_timeout is not None:
        if type(payload_timeout) is not int or not 1 <= payload_timeout <= max_timeout:
            raise HTTPException(400, f"payload timeout must be an integer from 1 to {max_timeout} seconds")
    effective_timeout = body.timeout_seconds if body.timeout_seconds is not None else (
        payload_timeout if payload_timeout is not None else default_task_timeout_seconds()
    )
    if not 1 <= effective_timeout <= max_timeout:
        raise HTTPException(400, f"timeout_seconds must be between 1 and {max_timeout}")
    initial_status = (
        "approval_required"
        if needs_approval
        else ("waiting_for_worker" if body.operation != OPERATION and not locals().get("node_online", True) else "queued")
    )
    temporary_policy_id = locals().get("temporary_policy_id", "")
    initial_approval_digest = ""
    initial_approval_expires = None
    if temporary_policy_id:
        from control_plane.worker_admin import task_approval_digest
        if not reason:
            reason = f"Owner-authorized 24h temporary access policy ({temporary_policy_id})"
        if not consequences:
            consequences = f"Executes authorized remote SSH operation on {body.payload.get('target')} under temporary 24h policy expiring {temp_remote_policy.get('expires_at')}."
        initial_approval_digest = task_approval_digest(
            {
                "task_id": task_id,
                "target_node": resolved_target,
                "operation": body.operation,
                "payload": body.payload,
                "client_id": client["client_id"],
                "user_identity": client["user"],
                "approval_reason": reason,
                "approval_consequences": consequences,
            }
        )
        initial_approval_expires = temp_remote_policy.get("expires_at")
    try:
        response, deduplicated = get_store().create_or_reuse_task(
            {
                "task_id": task_id,
                "target_node": resolved_target,
                "operation": body.operation,
                "payload": body.payload,
                "required_scope": required,
                "client_id": client["client_id"],
                "user_identity": client["user"],
                "requires_approval": needs_approval,
                # This is derived from the API's root-managed policy and authenticated
                # OAuth identity, never copied from a caller-supplied field.
                "trusted_execution": trusted_execution,
                "approval_reason": reason,
                "approval_consequences": consequences,
                "approval_digest": initial_approval_digest,
                "approval_expires_at": initial_approval_expires,
                "temporary_policy_id": temporary_policy_id,
                "timeout_seconds": effective_timeout,
                "idempotency_key": body.idempotency_key,
                "idempotent": body.idempotent,
                "max_attempts": body.max_attempts,
                "retry_backoff_seconds": body.retry_backoff_seconds,
                "initial_status": initial_status,
            }
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not deduplicated:
        AuditLogger().log(
            client["client_id"],
            client["user"],
            resolved_target,
            f"tasks:submit:{body.operation}",
            body.payload.get("resource", ""),
            "required" if needs_approval else "not_required",
            initial_status,
            request.client.host if request.client else None,
            {
                "task_id": task_id,
                "execution_policy": (
                    f"temporary_access:{temporary_policy_id}"
                    if temporary_policy_id
                    else ("owner_trusted" if trusted_execution else "standard")
                ),
                "timeout_seconds": effective_timeout,
                "idempotent": body.idempotent,
            },
        )
    if response:
        response.pop("trusted_execution", None)
        if deduplicated:
            response["deduplicated"] = True
    return _approval_metadata(response) if response else response


@router.get("/tasks")
def list_tasks(
    status: str | None = None,
    target_node: str | None = None,
    operation: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 50,
    offset: int = 0,
    client: dict = Depends(get_current_client),
):
    """List task history scoped to the caller (or all clients for nodes:admin)."""
    client_filter = None if "nodes:admin" in client["scopes"] else client["client_id"]
    tasks = get_store().list_tasks(
        client_id=client_filter,
        status=status,
        target_node=target_node,
        operation=operation,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    sanitized = []
    for item in tasks:
        item.pop("trusted_execution", None)
        sanitized.append(_approval_metadata(item))
    return {"tasks": sanitized, "count": len(sanitized), "limit": max(1, min(limit, 200)), "offset": max(0, offset)}


@router.get("/deployments")
def list_deployments(
    limit: int = 10,
    client: dict = Depends(require_scope("nodes:read")),
):
    """Return non-sensitive Coneale deployment status records without exposing private task payloads."""
    bounded = max(1, min(limit, 50))
    rows = get_store().list_tasks(operation=OPERATION, limit=bounded)
    deployments = []
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        deployments.append({
            "task_id": row["task_id"],
            "target_node": row.get("target_node"),
            "action": payload.get("action"),
            "release": payload.get("release") or payload.get("revision"),
            "status": row.get("status"),
            "lifecycle_state": row.get("lifecycle_state"),
            "requires_approval": bool(row.get("requires_approval")),
            "approved": bool(row.get("approved")),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "completed_at": row.get("completed_at"),
            "verification": result.get("verification"),
            "error": row.get("error"),
        })
    return {"deployments": deployments, "count": len(deployments)}


@router.get("/tasks/pending-approval")
def list_pending_approval(
    limit: int = 50, client: dict = Depends(require_scope("tasks:approve"))
):
    if client["client_type"] == "external-brain":
        raise HTTPException(403, "External-brain clients cannot approve tasks")
    cutoff = (datetime.now(timezone.utc) - APPROVAL_TTL).isoformat()
    for expired in get_store().expire_pending_approvals(cutoff):
        AuditLogger().log(
            expired["client_id"], expired["user_identity"], expired["target_node"],
            "tasks:approval_expired", expired["task_id"], "expired", "expired", None,
        )
    return {"tasks": [_approval_metadata(task) for task in get_store().list_pending_approval(limit)]}


@router.get("/tasks/owner-overview")
def get_owner_overview(client: dict = Depends(require_scope("tasks:approve"))):
    """Return operational metadata for the owner console without payloads or logs."""
    if client["client_type"] == "external-brain" or not client["client_id"].startswith("owner-approval-bridge-"):
        raise HTTPException(403, "Approval relay identity required")
    store = get_store()
    workers = [
        {key: node[key] for key in ("node_id", "status", "last_seen")}
        for node in store.list_nodes()
    ]
    cutoff = (datetime.now(timezone.utc) - APPROVAL_TTL).isoformat()
    with store.connect() as db:
        pending = db.execute(
            "SELECT count(*) FROM tasks WHERE status='approval_required' AND created_at>?", (cutoff,)
        ).fetchone()[0]
        operations = db.execute(
            """SELECT task_id,target_node,operation,status,updated_at
               FROM tasks WHERE status='failed' OR operation='owner_maintenance'
               ORDER BY updated_at DESC,task_id LIMIT 12"""
        ).fetchall()
        candidates = db.execute(
            """SELECT c.client_id,c.client_type,t.scopes_json FROM clients c
            JOIN tokens t ON t.client_id=c.client_id
            WHERE c.client_type='hermes' AND c.revoked=0 AND t.revoked=0
            AND (t.expires_at IS NULL OR t.expires_at>?) ORDER BY c.client_id""",
            (datetime.now(timezone.utc).isoformat(),),
        ).fetchall()
    native = {r["client_id"]:{"client_id":r["client_id"],"client_type":r["client_type"]}
              for r in candidates if "context:read" in json.loads(r["scopes_json"])}
    return {"workers": workers, "pending": pending, "operations": [dict(row) for row in operations], "native_connector_clients": list(native.values())}


@router.get("/tasks/provider-alerts")
def provider_alerts(client: dict=Depends(require_scope("tasks:approve"))):
    if client.get("client_type")!="approval-bridge":raise HTTPException(403,"Approval relay identity required")
    from control_plane.cloud.lightning import manager
    m=manager(get_store())
    if m is None:return {"alerts":[]}
    state=m.view()
    if not state.get("owner_attention_required"):return {"alerts":[]}
    import hashlib
    code=hashlib.sha256(str(state.get("session_started_at")).encode()).hexdigest()[:20]
    return {"alerts":[{"id":"lightning-"+code,"message":"Coneale cannot confirm Lightning Studio shutdown. Check scratch-studio-devbox immediately in Lightning to prevent paid usage. Automatic new work is blocked."}]}


@router.get("/tasks/{task_id}")
def get_task(
    task_id: str,
    wait_seconds: float = 0,
    client: dict = Depends(get_current_client),
):
    """Read an owned task, optionally waiting briefly for a state transition.

    The bounded wait lets a native gateway monitor approval and execution without
    hammering the API. It is deliberately not a durable workflow by itself; the
    caller must persist its continuation in its own session/delegation store.
    """
    if not 0 <= wait_seconds <= 30:
        raise HTTPException(400, "wait_seconds must be between 0 and 30")
    task = get_store().get_task(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if (
        task["client_id"] != client["client_id"]
        and "nodes:admin" not in client["scopes"]
    ):
        raise HTTPException(403, "Task belongs to another client")
    if wait_seconds:
        initial_status = task.get("status")
        deadline = time.monotonic() + wait_seconds
        terminal = {"completed", "failed", "rejected", "expired", "cancelled", "timed_out", "interrupted"}
        while time.monotonic() < deadline:
            if task.get("status") in terminal or task.get("status") != initial_status:
                break
            time.sleep(min(0.5, max(0, deadline - time.monotonic())))
            current = get_store().get_task(task_id)
            if not current:
                raise HTTPException(404, "Task not found")
            if current["client_id"] != client["client_id"] and "nodes:admin" not in client["scopes"]:
                raise HTTPException(403, "Task belongs to another client")
            task = current
            if task.get("status") in terminal or task.get("status") != initial_status:
                break
        else:
            task["wait_timed_out"] = True
    task.pop("trusted_execution", None)
    return _approval_metadata(task)


@router.get("/tasks/{task_id}/logs")
def get_task_logs(
    task_id: str,
    after_seq: int = 0,
    limit: int = 100,
    client: dict = Depends(get_current_client),
):
    """Retrieve bounded streaming log chunks and progress for an owned task."""
    task = get_store().get_task(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if task["client_id"] != client["client_id"] and "nodes:admin" not in client["scopes"]:
        raise HTTPException(403, "Task belongs to another client")
    chunks = get_store().get_task_logs(task_id, after_seq=after_seq, limit=limit)
    next_seq = chunks[-1]["seq"] if chunks else after_seq
    return {
        "task_id": task_id,
        "status": task["status"],
        "lifecycle_state": task.get("lifecycle_state"),
        "progress_percent": task.get("progress_percent"),
        "progress_message": task.get("progress_message", ""),
        "stdout_tail": task.get("stdout_tail", ""),
        "stderr_tail": task.get("stderr_tail", ""),
        "chunks": chunks,
        "next_seq": next_seq,
    }


@router.post("/tasks/{task_id}/approve")
def approve_task(
    task_id: str,
    request: Request,
    client: dict = Depends(require_scope("tasks:approve")),
):
    if client["client_type"] == "external-brain":
        raise HTTPException(403, "External-brain clients cannot approve tasks")
    task = get_store().get_task(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if not task["requires_approval"] or task["status"] != "approval_required":
        raise HTTPException(409, "Task is not awaiting approval")
    if client["client_type"] != "admin" or not client["client_id"].startswith("owner-approval-bridge-"):
        raise HTTPException(403, "Owner decisions must come from the verified Telegram approval bridge")
    cutoff = (datetime.now(timezone.utc) - APPROVAL_TTL).isoformat()
    if not get_store().approve_task(task_id, expires_after=cutoff):
        current = get_store().get_task(task_id)
        if current and current["status"] == "approval_required" and current["created_at"] <= cutoff:
            expired = get_store().expire_pending_approvals(cutoff)
            if any(item["task_id"] == task_id for item in expired):
                AuditLogger().log(
                    task["client_id"], task["user_identity"], task["target_node"],
                    "tasks:approval_expired", task_id, "expired", "expired",
                    request.client.host if request.client else None,
                )
                raise HTTPException(410, "Approval expired")
        raise HTTPException(409, "Approval could not be recorded")
    AuditLogger().log(
        client["client_id"],
        client["user"],
        task["target_node"],
        "tasks:approve",
        task_id,
        "approved",
        APPROVED_STATUS if task["operation"] == OPERATION else "queued",
        request.client.host if request.client else None,
    )
    return _approval_metadata(get_store().get_task(task_id))


@router.get("/tasks/{task_id}/approval-status")
def get_approval_status(
    task_id: str, client: dict = Depends(require_scope("tasks:approve"))
):
    """Narrow status polling for the private Telegram approval relay only."""
    if client["client_type"] == "external-brain" or not client["client_id"].startswith("owner-approval-bridge-"):
        raise HTTPException(403, "Approval relay identity required")
    task = get_store().get_task(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    return {
        "task_id": task["task_id"], "status": task["status"],
        "approved": task["approved"], "operation": task["operation"],
        "target_node": task["target_node"], "updated_at": task["updated_at"],
        "exit_code": result.get("returncode") if isinstance(result, dict) else None,
        "failure_category": (
            "maintenance" if task["operation"] == OPERATION else "worker"
        ) if task["status"] == "failed" else None,
        "deployment_phase": result.get("deployment_phase") if task["operation"] == OPERATION else None,
        "rollback": result.get("rollback") if task["operation"] == OPERATION else None,
        "verification": result.get("verification") if isinstance(result, dict) else None,
    }


@router.post("/tasks/{task_id}/cancel")
def cancel_task(
    task_id: str,
    request: Request,
    client: dict = Depends(require_scope("tasks:approve")),
):
    """Owner-only cancellation for pending, queued, or running worker tasks."""
    if client["client_type"] == "external-brain":
        raise HTTPException(403, "External-brain clients cannot cancel owner tasks")
    task = get_store().get_task(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    if task["status"] not in {"approval_required", "queued", "waiting_for_worker", "running", APPROVED_STATUS}:
        raise HTTPException(409, "Task is already terminal or cancelling")
    if task["status"] == "running" and task["operation"] == OPERATION:
        raise HTTPException(409, "Active Oracle maintenance task cannot be aborted mid-rollback")
    outcome = get_store().cancel_task(task_id)
    if not outcome:
        raise HTTPException(409, "Task state changed before cancellation")
    AuditLogger().log(
        client["client_id"],
        client["user"],
        task["target_node"],
        "tasks:cancel" if outcome == "cancelled" else "tasks:cancel_requested",
        task_id,
        outcome,
        outcome,
        request.client.host if request.client else None,
    )
    cancelled = get_store().get_task(task_id)
    if cancelled:
        cancelled.pop("trusted_execution", None)
    return cancelled
