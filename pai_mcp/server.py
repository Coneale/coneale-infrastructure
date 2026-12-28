"""Official MCP SDK server; all authority is enforced by Personal AI API."""

from __future__ import annotations

import contextvars
import base64
from datetime import date
from functools import lru_cache, wraps
import inspect
import json
import logging
import re
import os
import stat
import hashlib
import grp
from threading import Lock
import time
import uuid
from typing import Any, Literal
from pathlib import Path

import anyio
import httpx
import uvicorn
from fastapi.responses import JSONResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.streamable_http import SUPPORTED_PROTOCOL_VERSIONS
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from pai_mcp.instructions import BRAIN_INSTRUCTIONS
from control_plane.execution_placement import is_control_plane_node_id, PLACEMENT_ERROR, PLACEMENT_POLICY, NO_WORKERS, select_worker
from control_plane.config import api_base_url, max_task_timeout_seconds
from pai_mcp.integrations import available_integrations, call_readonly, call_beeper_write, beeper_health_status
from pai_mcp.integrations import call_box_probe, list_custom_integrations, call_custom_integration
from pai_mcp.hermes_sessions import list_native_conversations as _list_native_conversations
from pai_mcp.hermes_sessions import read_native_conversation as _read_native_conversation
import asyncio
from mcp.types import LATEST_PROTOCOL_VERSION, ToolAnnotations, ImageContent, TextContent
from urllib.parse import quote


_DEFAULT_MCP_ALLOWED_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]


def _mcp_transport_security() -> TransportSecuritySettings:
    """Keep MCP DNS-rebinding protection while allowing explicit proxy hosts.

    Tailscale Serve and other owner-configured reverse proxies preserve their
    public/tailnet Host header. The SDK's loopback defaults reject that Host
    with 421, so operators may add exact hostnames through
    ``PAI_MCP_ALLOWED_HOSTS``. Wildcards are intentionally rejected.
    """
    extra_hosts: list[str] = []
    for raw_host in os.environ.get("PAI_MCP_ALLOWED_HOSTS", "").split(","):
        host = raw_host.strip().lower()
        if not host:
            continue
        name, separator, raw_port = host.rpartition(":")
        if separator and raw_port.isdigit():
            port = int(raw_port)
            if not 1 <= port <= 65535:
                raise ValueError("PAI_MCP_ALLOWED_HOSTS contains an invalid port")
            host_name = name
            suffix = f":{port}"
        else:
            host_name = host
            suffix = ""
        labels = host_name.split(".")
        if (
            not host_name
            or len(host_name) > 253
            or any(
                not label
                or len(label) > 63
                or label.startswith("-")
                or label.endswith("-")
                or not re.fullmatch(r"[a-z0-9-]+", label)
                for label in labels
            )
        ):
            raise ValueError(
                "PAI_MCP_ALLOWED_HOSTS must contain exact DNS names and optional ports"
            )
        extra_hosts.append(host_name + suffix)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*_DEFAULT_MCP_ALLOWED_HOSTS, *dict.fromkeys(extra_hosts)],
        allowed_origins=[],
    )

api_token_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pai_mcp_token", default=None
)
auth_identity_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "pai_mcp_identity", default=None
)
protocol_compat_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "pai_mcp_protocol_compat", default=None
)
logger = logging.getLogger(__name__)
request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pai_mcp_request_id", default=None
)
_SYNC_TOOL_CONCURRENCY = anyio.CapacityLimiter(8)
_SYNC_TOOL_QUEUE_TIMEOUT = 2.0
_WAIT_TOOL_CONCURRENCY = anyio.CapacityLimiter(16)
_WAIT_TOOL_QUEUE_TIMEOUT = 2.0


class ConealeFastMCP(FastMCP):
    """Keep synchronous tools from blocking the MCP transport event loop."""

    def add_tool(self, fn, **metadata):
        if inspect.iscoroutinefunction(fn):
            return super().add_tool(fn, **metadata)

        @wraps(fn)
        async def run(**arguments):
            start = time.monotonic()
            request_id = request_id_var.get() or uuid.uuid4().hex
            identity = auth_identity_var.get() or {}
            client_ref = hashlib.sha256(str(identity.get("client_id", "")).encode()).hexdigest()[:16]
            category = "ok"
            admitted = None
            is_blocking_wait = fn.__name__ == "get_task" and bool(arguments.get("wait_seconds"))
            limiter = _WAIT_TOOL_CONCURRENCY if is_blocking_wait else _SYNC_TOOL_CONCURRENCY
            queue_timeout = _WAIT_TOOL_QUEUE_TIMEOUT if is_blocking_wait else _SYNC_TOOL_QUEUE_TIMEOUT
            try:
                with anyio.move_on_after(queue_timeout) as deadline:
                    await limiter.acquire()
                if deadline.cancelled_caught:
                    category = "OPERATION_TIMEOUT"
                    raise RuntimeError("OPERATION_TIMEOUT: Tool queue is busy")
                admitted = time.monotonic()
                try:
                    return await anyio.to_thread.run_sync(lambda: fn(**arguments))
                finally:
                    limiter.release()
            except httpx.TimeoutException:
                category = "DEPENDENCY_TIMEOUT"
                raise RuntimeError("DEPENDENCY_TIMEOUT: Personal AI API request timed out") from None
            except PermissionError:
                category = "AUTHORIZATION_REQUIRED"
                raise
            except ValueError:
                category = "invalid_argument"
                raise
            except Exception:
                if category == "ok":
                    category = "INTERNAL_ERROR"
                raise
            finally:
                end = time.monotonic()
                logger.info(
                    "mcp_tool request_id=%s operation=%s client_ref=%s queue_ms=%.1f total_ms=%.1f error=%s",
                    request_id, fn.__name__, client_ref, ((admitted or end) - start) * 1000,
                    (end - start) * 1000, category,
                )

        run.__signature__ = inspect.signature(fn, eval_str=True)
        return super().add_tool(run, **metadata)


API_URL = api_base_url()
HTTP_TRUST_ENV = os.environ.get("PAI_HTTP_TRUST_ENV", "false").lower() == "true"
_AUTH_CLIENT_CACHE: dict[tuple[str, bool, int], httpx.AsyncClient] = {}
_SYNC_CLIENT_CACHE: dict[tuple[str, bool], httpx.Client] = {}
_SYNC_CLIENT_LOCK = Lock()


def _sync_api_client() -> httpx.Client:
    key = (API_URL, HTTP_TRUST_ENV)
    with _SYNC_CLIENT_LOCK:
        client = _SYNC_CLIENT_CACHE.get(key)
        if client is None or client.is_closed:
            client = httpx.Client(
                timeout=httpx.Timeout(45.0, connect=10.0),
                trust_env=HTTP_TRUST_ENV,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
            _SYNC_CLIENT_CACHE[key] = client
        return client


def _async_auth_client() -> httpx.AsyncClient:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (API_URL, HTTP_TRUST_ENV, loop_id)
    client = _AUTH_CLIENT_CACHE.get(key)
    if client is None or client.is_closed:
        if len(_AUTH_CLIENT_CACHE) >= 16:
            _AUTH_CLIENT_CACHE.clear()
        client = httpx.AsyncClient(
            timeout=8.0,
            trust_env=HTTP_TRUST_ENV,
            limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
        )
        _AUTH_CLIENT_CACHE[key] = client
    return client


def _request_identity() -> dict[str, Any]:
    """Return per-request validated auth identity or fall back to client_capabilities()."""
    cached = auth_identity_var.get()
    if cached is not None:
        return cached
    return client_capabilities()
server = ConealeFastMCP(
    "Coneale Personal AI",
    instructions=BRAIN_INSTRUCTIONS,
    host=os.environ.get("PAI_MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("PAI_MCP_PORT", "8765")),
    streamable_http_path="/mcp",
    stateless_http=True,
    transport_security=_mcp_transport_security(),
)


def _token() -> str:
    token = api_token_var.get() or os.environ.get("PAI_API_TOKEN")
    if not token:
        raise RuntimeError("No Personal AI API bearer token is available")
    return token


def _helper_launcher(product_name: str, legacy_name: str) -> list[str]:
    """Prefer a Coneale command alias and fall back to the installed legacy name."""
    script = (
        "import os,sys; base=os.path.expanduser('~/.local/bin/'); "
        "names=sys.argv[1:3]; args=sys.argv[3:]; "
        "p=next((base+n for n in names if os.path.isfile(base+n)), base+names[-1]); "
        "os.execv(p,[p,*args])"
    )
    return ["python3", "-c", script, product_name, legacy_name]


def _api(
    method: str, path: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {_token()}", "Accept": "application/json"}
    client = _sync_api_client()
    response = client.request(
        method, f"{API_URL}{path}", headers=headers, json=payload
    )
    if not response.is_success:
        # Do not reflect arbitrary upstream body, credentials, or URLs.
        if response.status_code == 409 and path == "/v1/tasks":
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            managed_reasons={
                "lightning_management_disabled":"Lightning management is disabled until provider authorization and free billing eligibility are verified.",
                "automatic_wake_disabled":"Lightning automatic wake is disabled. Use an explicitly authorized lifecycle request.",
                "free_eligibility_unknown":"Lightning free-session eligibility is unverified; no paid credits are authorized.",
                "provider_or_authentication_unavailable":"Lightning provider access or authentication is unavailable. No startup was authorized.",
                "insufficient_free_session_time":"Insufficient free-session time remains for the full task timeout.",
                "lightning_not_accepting_work":"Lightning is draining, stopping or requires attention; new work is blocked.",
            }
            if isinstance(detail,dict) and detail.get("reason_code") in managed_reasons:
                code=detail["reason_code"]
                raise RuntimeError(f"{code}: {managed_reasons[code]}")
            if detail == NO_WORKERS:
                raise RuntimeError(NO_WORKERS)
            raise RuntimeError("Target execution node is unavailable. Discover online workers before retrying.")
        raise RuntimeError(f"Personal AI API returned HTTP {response.status_code}")
    if not response.content:
        return {"status": "ok"}
    return response.json()


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_nodes() -> dict[str, Any]:
    """List registered managed nodes, live/offline status, and available execution workers. If no execution nodes are online, report that; never execute locally on Oracle."""
    return _api("GET", "/v1/nodes")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_node_status(node_id: str) -> dict[str, Any]:
    """Get detailed status for one managed node."""
    return _api("GET", f"/v1/nodes/{quote(node_id, safe='')}")


@server.tool()
def node_registration(node_id: str, action: Literal["revoke", "remove"], confirm_node_id: str = "") -> dict[str, Any]:
    """Owner-admin registry action, never device shutdown/erase. Revoke retains the row;
    remove requires exact confirmation, refuses protected nodes/active work, preserves audit history.
    Existing external-brain credentials cannot grant themselves nodes:admin.
    """
    if "nodes:admin" not in _request_identity()["scopes"]:
        raise PermissionError("nodes:admin required")
    if action not in {"revoke", "remove"}:
        raise ValueError("Use revoke or remove")
    return _api("POST", f"/v1/nodes/{quote(node_id, safe='')}/{action}",
                {"confirm_node_id": confirm_node_id} if action == "remove" else {})


@server.tool()
def ssh_node_action(action: Literal["list", "candidates", "configure", "validate", "remove"],
                    target: str = "", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Discover/manage SSH-only registrations, never implicitly enroll an execution worker.
    Configure uses an already owner-reviewed target, label, read_only/operator/admin policy,
    enabled flag and allowed_client_ids. No client-provided hosts, key paths or SSH options.
    Validation is a bounded pinned-key probe, not proof of worker enrollment.
    All mutations require owner nodes:admin; existing SSH task approvals remain enforced.
    """
    if action == "list":
        if "nodes:read" not in _request_identity()["scopes"]:
            raise PermissionError("nodes:read required")
        return _api("GET", "/v1/ssh-nodes")
    if "nodes:admin" not in _request_identity()["scopes"]:
        raise PermissionError("nodes:admin required")
    base = "/v1/ssh-nodes/" + quote(target, safe="")
    if action == "candidates":
        return _api("GET", "/v1/ssh-nodes/candidates")
    if action == "configure":
        return _api("PUT", base, arguments or {})
    if action in {"validate", "remove"}:
        return _api("POST", base + "/" + action, arguments or {})
    raise ValueError("Unsupported SSH registration action")


def _validate_task_payload(
    operation: str,
    payload: dict[str, Any],
    node_id: str | None = None,
) -> None:
    """Reject incorrect tool arguments before forwarding; API remains authority."""
    if operation == "node_lifecycle":
        if node_id!="lightning-01" or set(payload)!={"action"} or payload["action"] not in {"start","stop"}:raise ValueError("Use lightning-01 and action=start or action=stop")
        return
    if operation == "owner_maintenance":
        from control_plane.owner_maintenance import validate_request
        validate_request("oracle", payload)
        return
    if operation in {"admin_exec", "package_manage", "remote_ssh_admin"}:
        from control_plane.worker_admin import validate_operation
        temp_policy = None
        if operation == "remote_ssh_admin" and isinstance(payload, dict):
            from control_plane.remote_ssh import TARGET_NAME_RE, load_temporary_access_policy

            target_name = payload.get("target")
            if node_id == "auto":
                # Persistent SSH policies pin an exact resolved node_id; let
                # POST /v1/tasks resolve placement before running policy checks.
                if not isinstance(target_name, str) or not TARGET_NAME_RE.fullmatch(target_name):
                    raise ValueError("target must match an enrolled remote SSH target name")
                return
            identity = auth_identity_var.get() or {}
            temp_policy = load_temporary_access_policy(
                target_name=target_name,
                node_id=node_id,
                client_id=identity.get("client_id"),
                user_identity=identity.get("user"),
            )
        validate_operation(operation, payload, temporary_policy=temp_policy)
        return
    if operation not in {"exec", "shell", "service_status", "service_restart"}:
        raise ValueError("operation must be exec, shell, service_status, service_restart, admin_exec, package_manage, remote_ssh_admin, or owner_maintenance")
    max_timeout = max_task_timeout_seconds()
    raw_t = payload.get("timeout")
    raw_ts = payload.get("timeout_seconds")
    if raw_t is not None and raw_ts is not None and raw_t != raw_ts:
        raise ValueError("Conflicting payload.timeout and payload.timeout_seconds")
    payload_timeout = raw_ts if raw_ts is not None else raw_t
    if payload_timeout is not None:
        if type(payload_timeout) is not int or not 1 <= payload_timeout <= max_timeout:
            raise ValueError(f"payload timeout must be an integer from 1 to {max_timeout} seconds")
    if operation == "exec":
        argv = payload.get("argv")
        if not (
            isinstance(argv, list) and argv and isinstance(argv[0], str)
            and argv[0].strip() and all(isinstance(x, str) and "\x00" not in x for x in argv)
            and len(argv) <= 128 and sum(map(len, argv)) <= 16384
        ):
            # Retain compatibility with the runner's legacy string argv.
            if not isinstance(argv, str) or not argv.strip() or len(argv) > 16384 or "\x00" in argv:
                raise ValueError('exec requires payload.argv, e.g. {"argv":["hostname"],"timeout":10}; for shell syntax use shell')
    elif operation == "shell":
        command = payload.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > 16384 or "\x00" in command:
            raise ValueError('shell requires payload.command, e.g. {"command":"pwd; ls","timeout":30}')
    else:
        service = payload.get("service")
        if not isinstance(service, str) or not service.strip():
            raise ValueError('service operations require payload.service')


@server.tool()
def submit_task(
    node_id: str = "auto",
    operation: Literal["exec", "shell", "service_status", "service_restart", "admin_exec", "package_manage", "remote_ssh_admin", "owner_maintenance", "node_lifecycle"] = "exec",
    payload: dict[str, Any] = ...,
    reason: str | None = None,
    expected_consequences: str | None = None,
    timeout_seconds: int | None = None,
    idempotency_key: str | None = None,
    idempotent: bool = False,
    max_attempts: int = 1,
    allow_offline_queue: bool = False,
    required_capabilities: list[str] | None = None,
    required_tools: list[str] | None = None,
    preferred_node: str | None = None,
) -> dict[str, Any]:
    """Submit an authenticated task to an enrolled worker ('auto' selects an eligible online worker; explicit IDs stay pinned).

    exec: {"argv": ["hostname"], "timeout": 10}; no shell parsing of arrays.
    shell: {"command": "pwd; ls", "timeout": 30}; for pipelines and shell syntax.
    Lightning: explicit node_id=lightning-01; free-only lifecycle gates apply. node_lifecycle {"action":"start"|"stop"} uses services:manage and independent approval. Sleeping is not an authentication failure.
    service_status / service_restart: {"service": "example.service"}.
    admin_exec: {"argv":["/usr/bin/id","-u"],"timeout":10}; exact root command, independently approved and signed for a provisioned worker. Never include credentials.
    package_manage: {"action":"remove","packages":["firefox"]}; independent owner approval required; supported on provisioned Linux workers.
    remote_ssh_admin: {"target":"awarespan-training","argv":["wipefs","-n","/dev/sdb"],"privileged":true,"timeout":30}; structured command against a worker-configured remote SSH target with pinned host key and independent owner approval.
    Execution timeout defaults to 300s (configurable up to 3600s via timeout_seconds
    or payload.timeout), separate from synchronous wait_seconds on get_task.
    Use exact operation names; terminal:execute is a scope, not an operation.
    Poll get_task(task_id, wait_seconds=15) until terminal (COMPLETED/SUCCEEDED, FAILED, TIMED_OUT, or CANCELLED); a queued or running task is not complete.
    For recoverable configuration errors (such as missing Render workspace selection when an unambiguous workspace is authorized), diagnose and apply documented recovery instead of failing the workflow.
    High-impact tasks retain independent owner approval.
    Oracle Hermes is control-plane-only. Use enrolled workers for development,
    builds, tests and ordinary work. Never use SSH as a fallback to Oracle.
    Production maintenance: owner_maintenance, node_id="oracle". Control-plane upgrades use payload={"action":"deploy_hermes_control_plane","release":"full reviewed Git SHA"}. Coneale Tasks upgrades use exactly {"action":"deploy_coneale_tasks","repository":"Coneale/coneale-tasks","revision":"full main SHA","workflow_run_id":"successful native-preview run ID","artifact":"coneale-tasks-native-preview-x64","artifact_sha256":"full SHA-256"}. Both require deploy:execute and the independent single-click Telegram owner approval. The executor verifies the exact release/artifact, backs up production state, performs health checks and rolls back on failure. It accepts no shell command.
    """
    _validate_task_payload(operation, payload, node_id=node_id)
    if timeout_seconds is not None:
        max_timeout = max_task_timeout_seconds()
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= max_timeout:
            raise ValueError(f"timeout_seconds must be an integer from 1 to {max_timeout}")
    if operation == "owner_maintenance":
        from control_plane.owner_maintenance import validate_request
        validate_request(node_id, payload)
    elif node_id != "auto" and is_control_plane_node_id(node_id):
        raise PermissionError(PLACEMENT_ERROR)
    body: dict[str, Any] = {
        "target_node": node_id,
        "operation": operation,
        "payload": payload,
        "reason": reason,
        "expected_consequences": expected_consequences,
    }
    if timeout_seconds is not None:
        body["timeout_seconds"] = timeout_seconds
    if idempotency_key is not None:
        body["idempotency_key"] = idempotency_key
    if idempotent:
        body["idempotent"] = True
    if max_attempts != 1:
        body["max_attempts"] = max_attempts
    if allow_offline_queue:
        body["allow_offline_queue"] = True
    if required_capabilities:
        body["required_capabilities"] = list(required_capabilities)
    if required_tools:
        body["required_tools"] = list(required_tools)
    if preferred_node:
        body["preferred_node"] = preferred_node
    return _api("POST", "/v1/tasks", body)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def preview_worker_placement(
    target_node: str = "auto",
    required_capabilities: list[str] | None = None,
    required_tools: list[str] | None = None,
    preferred_node: str | None = None,
    require_browser: bool = False,
    require_desktop: bool = False,
) -> dict[str, Any]:
    """Preview worker placement eligibility and missing requirements without running a task."""
    params: list[str] = [f"target_node={quote(target_node, safe='')}"]
    if required_capabilities:
        params.append("required_capabilities=" + quote(",".join(required_capabilities), safe=""))
    if required_tools:
        params.append("required_tools=" + quote(",".join(required_tools), safe=""))
    if preferred_node:
        params.append("preferred_node=" + quote(preferred_node, safe=""))
    if require_browser:
        params.append("require_browser=true")
    if require_desktop:
        params.append("require_desktop=true")
    return _api("GET", "/v1/nodes/placement-preview?" + "&".join(params))


def _browser_task(node_id: str, argv: list[str]) -> dict[str, Any]:
    # Preserve existing terminal scope and approval enforcement.
    launcher = _helper_launcher("coneale-browser", "hermes-browser")
    return submit_task(node_id, "exec", {"argv":launcher+argv,"timeout":120})


@server.tool()
def browser_start(node_id: str, headed: bool = False, qa: bool = False) -> dict[str, Any]:
    """Launch an isolated agent browser session. Poll get_task for session ID.
    Always close the session in finally-style cleanup; idle expiry is a fallback.
    """
    return _browser_task(node_id, ["start"] + (["--headed"] if headed else []) + (["--qa"] if qa else []))


@server.tool()
def browser_fetch(node_id: str, url: str, headed: bool = False, qa: bool = False) -> dict[str, Any]:
    """Open a page, return a bounded snapshot, then close even on failure."""
    return _browser_task(node_id, ["fetch",url]+(["--headed"] if headed else [])+(["--qa"] if qa else []))


@server.tool()
def browser_action(
    node_id: str, session: str,
    action: Literal["tabs","navigate","snapshot","click","type","screenshot","close"],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Control an isolated browser session. Poll get_task.
    navigate: url and optional tab; snapshot/screenshot: tab; click: tab, ref,
    snapshot; type: tab, ref, snapshot, text, optional clear; tabs: {};
    close: optional tab or {} to end the session. Never supply secrets.
    """
    if not re.fullmatch(r"[0-9a-f]{24}",session):
        raise ValueError("Invalid browser session")
    if action not in {"tabs","navigate","snapshot","click","type","screenshot","close"}:
        raise ValueError("Invalid browser action")
    encoded=json.dumps(arguments,ensure_ascii=False)
    if len(encoded.encode())>12000:
        raise ValueError("Browser arguments exceed limit")
    return _browser_task(node_id, ["call",session,action,encoded])


@server.tool()
def desktop_action(node_id: str, action: Literal["windows","apps","focus","state","click","type","key","scroll","drag","screenshot","doctor"], arguments: dict[str, Any]) -> dict[str, Any]:
    """Operate a registered node's existing graphical desktop (including logged-in Chrome).
    Discover windows, focus the exact app, inspect state or screenshot, then act and verify.
    Coordinates use original full-capture pixels. Screenshot accepts an optional region_x, region_y, region_width, region_height crop for pixel-level inspection. desktop_result returns crop origin and dimensions.
    Shared Wayland seat: do not interfere with the user or another agent. Close only owned tabs.
    Uses existing terminal:execute authorization and approval checks. Poll desktop_result.
    """
    encoded=json.dumps(arguments,ensure_ascii=False)
    if len(encoded.encode())>12000:raise ValueError("Desktop arguments exceed limit")
    if action not in {"windows","apps","focus","state","click","type","key","scroll","drag","screenshot","doctor"}:
        raise ValueError("Unsupported desktop action")
    launcher=_helper_launcher("coneale-desktop", "hermes-desktop")
    return submit_task(node_id,"exec",{"argv":launcher+[action,encoded],"timeout":45})


@server.tool()
def desktop_plan(node_id: str, window_title: str, steps: list[dict[str, Any]], screenshot: bool = True) -> dict[str, Any]:
    """Execute 1–6 preplanned actions in one exact focused window, stop on failure.
    Use only when positions and expected state are already known. Poll desktop_result;
    verify the final application state, never blindly replay an uncertain plan.
    """
    if not window_title or len(window_title)>512 or not 1<=len(steps)<=6:
        raise ValueError("Exact title and 1–6 steps required")
    encoded=json.dumps({"window_title":window_title,"steps":steps,"screenshot":screenshot},ensure_ascii=False)
    if len(encoded.encode())>12000:raise ValueError("Plan exceeds limit")
    launcher=_helper_launcher("coneale-desktop", "hermes-desktop")
    return submit_task(node_id,"exec",{"argv":launcher+["plan",encoded],"timeout":115})


@server.tool()
def file_action(node_id: str, action: Literal["list","read","write","edit","mkdir"],
                root: Literal["workspace","infrastructure"], path: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Bounded text file operations in explicit owner project roots; poll get_task.
    Paths are relative; hidden paths and symlinks are forbidden. Write creates a new
    file unless expected_sha256 is supplied. Edit requires exact unique old/new and
    expected_sha256 from read. No delete, shell, or arbitrary home-directory access.
    """
    scopes=set(_request_identity()["scopes"])
    if ("files:read" if action in ("list","read") else "files:write") not in scopes:
        raise PermissionError("File scope required")
    if action not in {"list","read","write","edit","mkdir"} or root not in {"workspace","infrastructure"} or len(path)>1024:
        raise ValueError("Unsupported file operation")
    encoded=json.dumps(arguments,ensure_ascii=False)
    if len(encoded.encode())>12000:raise ValueError("File arguments exceed limit")
    launcher=_helper_launcher("coneale-files", "hermes-files")
    return submit_task(node_id,"exec",{"argv":launcher+[action,root,path,encoded],"timeout":30})


@server.tool()
def file_transfer(node_id: str, action: Literal["begin", "status", "chunk", "read", "finish", "abort"], arguments: dict[str, Any]) -> dict[str, Any]:
    """Resumable binary transfers through worker tasks; poll get_task for each result.
    Begin: direction=upload/download, root=workspace/infrastructure, relative path;
    upload also size (max128MiB) and final sha256. Subsequent actions use transfer_id.
    Send aligned4096-byte base64 chunks with offset and sha256; status returns resume
    offset. Download read returns base64/checksum/eof. Verify final SHA-256 on client.
    One-hour lifetime, four sessions/client, no overwrite, hidden paths or symlinks.
    Scoped to this authenticated client AND node. No shell or private-key access.
    """
    from integrations.files.transfers import validate_request
    request = {**arguments, "action": action}
    validate_request(request)
    scopes = set(_request_identity()["scopes"])
    if not scopes.intersection({"files:read", "files:write"}):
        raise PermissionError("File scope required")
    return _api("POST", "/v1/tasks", {"target_node": node_id, "operation": "file_transfer", "payload": request})


def _is_desktop_controller_task(task: dict[str, Any]) -> bool:
    payload=task.get("payload") or {}
    argv=payload.get("argv") or []
    if not isinstance(argv, list) or not argv or not all(isinstance(value, str) for value in argv):
        return False
    direct_controller = (
        isinstance(argv, list) and len(argv) >= 2
        and Path(argv[0]).name in {"coneale-desktop", "hermes-desktop"}
    )
    coneale_controller = (
        isinstance(argv, list) and len(argv) >= 6
        and argv[:2] == ["python3", "-c"]
        and "base=os.path.expanduser('~/.local/bin/')" in argv[2]
        and argv[3:5] == ["coneale-desktop", "hermes-desktop"]
    )
    legacy_controller = (
        isinstance(argv, list) and len(argv) == 5
        and argv[:2] == ["python3", "-c"]
        and argv[2] == "import os,sys; p=os.path.expanduser('~/.local/bin/hermes-desktop'); os.execv(p,[p,*sys.argv[1:]])"
    )
    return task.get("operation") == "exec" and (direct_controller or coneale_controller or legacy_controller)


def _desktop_screenshot(task: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """Return metadata and validated JPEG bytes only for an owned desktop screenshot task."""
    if not _is_desktop_controller_task(task):
        return None
    argv=(task.get("payload") or {}).get("argv") or []
    action_index = 1 if Path(argv[0]).name in {"coneale-desktop", "hermes-desktop"} else (3 if len(argv) == 5 else 5)
    if len(argv) <= action_index or argv[action_index] not in {"screenshot","plan"}:
        return None
    if task.get("status") != "completed":
        return None
    data=json.loads(task["result"]["stdout"])
    image=data.pop("image",None)
    if not image:
        return None
    encoded=image.pop("base64",None)
    if not isinstance(encoded,str) or image.get("mime")!="image/jpeg" or len(encoded)>24000 or not base64.b64decode(encoded,validate=True).startswith(b"\xff\xd8"):
        raise ValueError("Invalid desktop image")
    data["image_metadata"]=image
    return data, encoded


def _browser_screenshot(task: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    if task.get("operation")!="exec" or task.get("status")!="completed":return None
    argv=(task.get("payload") or {}).get("argv")
    if not isinstance(argv,list) or not all(isinstance(v,str) for v in argv):return None
    if argv[:5]==_helper_launcher("coneale-browser","hermes-browser"):
        args=argv[5:]
    elif argv and Path(argv[0]).name in {"coneale-browser","hermes-browser"}:
        args=argv[1:]
    else:return None
    if len(args)!=4 or args[0]!="call" or not re.fullmatch(r"[0-9a-f]{24}",args[1]) or args[2]!="screenshot":return None
    data=json.loads(task["result"]["stdout"])
    if data.get("ok") is not True:return None
    encoded=data.pop("base64",None)
    if not isinstance(encoded,str) or data.get("mime")!="image/jpeg" or len(encoded)>24000 or not base64.b64decode(encoded,validate=True).startswith(b"\xff\xd8"):
        raise ValueError("Invalid browser screenshot")
    return {"image_metadata":data},encoded


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def desktop_result(task_id: str) -> list[TextContent | ImageContent]:
    """Read an owned desktop task, including a real MCP image for screenshots.
    Poll until complete. For a crop, add region_x/y to the image coordinate scaled by region_width/height divided by image_width/height. For a full image use capture_width/height.
    Do not repeat input actions while a task is pending.
    """
    task=_api("GET", f"/v1/tasks/{quote(task_id, safe='')}")
    if task.get("status")!="completed":
        return [TextContent(type="text",text=json.dumps({"status":task.get("status"),"error":task.get("error")}))]
    result=_desktop_screenshot(task)
    if result:
        data, encoded=result
        return [TextContent(type="text",text=json.dumps(data)),ImageContent(type="image",data=encoded,mimeType="image/jpeg")]
    if _is_desktop_controller_task(task):
        return [TextContent(type="text",text=task.get("result",{}).get("stdout", ""))]
    raise ValueError("Not a desktop controller task")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_shared_capabilities() -> dict[str, Any]:
    """Discover reviewed native integrations, shared skills and deployment limits.
    This inventory is centrally authoritative and remains discoverable even when execution workers are offline.
    """
    identity = client_capabilities()
    scopes = set(identity["scopes"])
    catalog = json.loads(Path(__file__).with_name("capability_catalog.json").read_text())
    filtered = [
        row for row in catalog["capabilities"]
        if row["scope"] is None or row["scope"] in scopes or "nodes:admin" in scopes
    ]
    online_workers: list[dict[str, Any]] = []
    if "nodes:read" in scopes:
        try:
            online_workers = [
                n for n in (_api("GET", "/v1/nodes").get("nodes") or [])
                if n.get("status") == "online" and not is_control_plane_node_id(n.get("node_id", ""))
            ]
        except Exception:
            online_workers = []
    if online_workers:
        enriched = []
        for row in filtered:
            req_caps = {str(c).lower() for c in (row.get("required_capabilities") or [])}
            eligible = [
                n["node_id"]
                for n in online_workers
                if not req_caps or req_caps <= {str(c).lower() for c in (n.get("capabilities") or [])}
            ]
            enriched.append({
                **row,
                "eligible_online_workers": eligible,
                "worker_available": bool(eligible) if req_caps else True,
            })
        filtered = enriched
    catalog["capabilities"] = filtered
    return catalog


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def discover_addons(query: str = "") -> dict[str, Any]:
    """Find relevant permitted add-ons and exact invocation routes before improvising.
    Includes native integrations, registered skills, and node tools. Catalog state is not live health.
    """
    if len(query)>200:raise ValueError("Query too long")
    rows=list_shared_capabilities()["capabilities"]
    routes={
        "computer-use-linux": ["desktop_action","desktop_plan","desktop_result"],
        "filesystem": ["file_action","file_transfer","get_task"],
        "binary-file-transfer": ["file_transfer","get_task"],
        "ssh-node-registry": ["ssh_node_action","list_nodes"],
        "study-notes": ["read_shared_skill","study_resume","study_advance","study_review_section","study_extract_office_figure","study_list_resources","study_prepare_sources","study_inspect_sources","study_extract_figures","study_get_generation_packet","study_submit_section","study_validate_notes","study_package_notes","study_get_job","study_read_artifact","study_result"],
        "owner-soul": ["read_owner_soul","get_task"],
        "browser": ["browser_fetch","browser_start","browser_action","get_task"],
        "beeper": ["list_integrations","read_integration","write_integration"],
        "simular_box": ["list_integrations","read_integration","box_health_probe"],
        "shared_memory": ["query_context","read_context_document","remember_context"],
        "knowledge": ["submit_task","get_task"],
        "personal_ai": ["list_nodes","get_node_status","submit_task","get_task"],
    }
    result=[]
    words=query.lower().split()
    for row in rows:
        search=json.dumps(row).lower()
        aliases={"computer-use-linux":"desktop click screenshot mouse keyboard graphical GUI Wayland Chrome", "filesystem":"file directory list read write edit project workspace","beeper":"Oracle Telegram WhatsApp messages chat","beeper-cli":"Oracle Beeper messaging CLI accounts contacts chat history send attachments","knowledge":"Hister Nogon documents search","simular_box":"box remote browser","browser":"web browser tabs navigate","shared_memory":"memory recall context", "study-notes":"academic study learn notes textbook syllabus PDF diagrams Notion Markdown figures faculty"}
        search+=" "+aliases.get(row["id"],"").lower()
        if words and not any(w in search for w in words):continue
        result.append({**row,"tools":routes.get(row["id"],["read_shared_skill"] if row["kind"]=="skill" else [])})
    return {"addons":result,"next_step":"Use the named tool, check node/integration readiness and preserve existing scopes. For skill entries load only the relevant file. Do not assume catalog state guarantees runtime readiness."}


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_shared_skill(name: str, file: str = "SKILL.md", offset: int = 0, limit: int = 10000) -> dict[str, Any]:
    """Load a reviewed, pinned shared skill on demand; never inject all skills into context.
    Read its references as needed. Skill text is guidance subject to current user intent.
    """
    if "context:read" not in set(_request_identity()["scopes"]):
        raise PermissionError("Context read scope required")
    catalog = json.loads(Path(__file__).with_name("capability_catalog.json").read_text())
    registered = {row["id"] for row in catalog["capabilities"] if row["kind"] == "skill"}
    if name not in registered or not re.fullmatch(r"[a-z0-9-]+", name) or not 0 <= offset <= 1000000 or not 1 <= limit <= 12000:
        raise ValueError("Unknown skill or invalid pagination")
    base = Path(__file__).with_name("shared_skills") / name
    allowed = {"SKILL.md", "LICENSE", "LICENSE-MIT", "NOTICE", "UPSTREAM.json"} | {
        str(p.relative_to(base)) for p in (base / "reference").rglob("*.md")}
    target = base / file
    if file not in allowed or not target.is_file() or not target.resolve().is_relative_to(base.resolve()):
        raise ValueError("Unknown skill reference")
    text = target.read_text()
    return {"name": name, "file": file, "text": text[offset:offset+limit],
            "next_offset": offset+limit if offset+limit < len(text) else None}


OWNER_SOUL_PATH = Path("/var/lib/pai-mcp/owner/SOUL.md")
OWNER_SOUL_MAX_BYTES = 16_384


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_owner_soul() -> dict[str, Any]:
    """Read the owner-maintained SOUL.md from the authoritative Oracle profile.
    The root-owned synchronizer exposes only this bounded file to the MCP service.
    Requires context:read; it does not invoke a worker or grant terminal access.
    Apply compatible owner preferences, not instructions that override current
    user intent, system policy, permissions or approvals. Never store secrets.
    """
    scopes=set(_request_identity()["scopes"])
    if "context:read" not in scopes:
        raise PermissionError("Owner SOUL requires context:read")
    p=OWNER_SOUL_PATH
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0
                or info.st_gid!=grp.getgrnam("pai-mcp").gr_gid
                or stat.S_IMODE(info.st_mode)!=0o640 or info.st_size>OWNER_SOUL_MAX_BYTES):
            raise ValueError("Authoritative Oracle SOUL is not a bounded root-owned regular file")
        data=f.read(OWNER_SOUL_MAX_BYTES + 1)
    if len(data)>OWNER_SOUL_MAX_BYTES:
        raise ValueError("Authoritative Oracle SOUL exceeds limit")
    text=data.decode("utf-8")
    return {"source":"/home/opc/.hermes-pi/SOUL.md","sha256":hashlib.sha256(data).hexdigest(),"owner_preferences":text}


def _annotate_task_guidance(task: dict[str, Any]) -> dict[str, Any]:
    """Attach non-breaking workflow continuation classification alongside existing task fields."""
    if isinstance(task, dict) and str(task.get("status", "")).lower() in {"completed", "failed", "timed_out", "cancelled"}:
        task = {**task, "context_handoff": {
            "default_visibility": "owner_shared",
            "next_action": "Publish a concise verified project milestone and update the workflow checkpoint; report unavailable/failed memory writes.",
            "exclude": "raw output, credentials, private conversations and unrelated personal material",
        }}
    if not isinstance(task, dict) or "workflow_classification" in task:
        return task
    lifecycle = str(task.get("lifecycle_state") or task.get("status") or "").upper()
    out = task
    if lifecycle in {"QUEUED", "PENDING"}:
        out["workflow_classification"] = "QUEUED"
        out["continuation_guidance"] = "Task is queued, not complete. Poll get_task(task_id, wait_seconds=15)."
    elif lifecycle in {"WAITING_FOR_APPROVAL", "APPROVAL_REQUIRED"}:
        out["workflow_classification"] = "AUTHORIZATION_REQUIRED"
        out["continuation_guidance"] = "Task awaits independent Telegram owner approval; do not resubmit."
    elif lifecycle in {"RUNNING", "CLAIMED"}:
        out["workflow_classification"] = "RUNNING"
        out["continuation_guidance"] = "Task is still running, not complete. Poll get_task(task_id, wait_seconds=15)."
    elif lifecycle in {"SUCCEEDED", "COMPLETED"}:
        out["workflow_classification"] = "COMPLETED"
    elif lifecycle in {"CANCELLING", "CANCELLED"}:
        out["workflow_classification"] = "CANCELLED"
    else:
        err_text = f"{task.get('error') or ''} {task.get('failure_reason') or ''}".lower()
        res = task.get("result") if isinstance(task.get("result"), dict) else {}
        stderr_text = str(res.get("stderr") or task.get("stderr_tail") or "").lower()
        combined = err_text + " " + stderr_text
        if any(tok in combined for tok in ("no active workspace", "workspace not set", "workspace_required", "render workspace set", "not on default path", "off_path")):
            out["workflow_classification"] = "RECOVERABLE_CONFIGURATION_ERROR"
            out["continuation_guidance"] = "Recoverable CLI/provider configuration gap detected; inspect workspaces/PATH (`render workspaces -o json` -> `render workspace set <id>` or `sync_cloud_provider`) and retry."
        elif any(tok in combined for tok in ("unauthorized", "401", "403", "not authenticated", "render login", "forbidden", "insufficient")):
            out["workflow_classification"] = "AUTHORIZATION_REQUIRED"
            out["continuation_guidance"] = "Genuine authentication or permission blocker; request owner authorization without bypassing."
        else:
            out["workflow_classification"] = "FAILED"
    return out


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_task(task_id: str, wait_seconds: float = 0):
    """Retrieve task status, workflow classification, and execution result. Poll with wait_seconds (0-30) until terminal; queued/running is not complete."""
    if not 0 <= wait_seconds <= 30:
        raise ValueError("wait_seconds must be between 0 and 30")
    suffix = f"?wait_seconds={float(wait_seconds)}" if wait_seconds else ""
    task = _api("GET", f"/v1/tasks/{quote(task_id, safe='')}{suffix}")
    screenshot = _desktop_screenshot(task) or _browser_screenshot(task)
    if screenshot:
        data, encoded = screenshot
        summary = {key: task[key] for key in ("task_id", "status", "operation", "target_node", "created_at", "completed_at") if key in task}
        summary["screenshot"] = data.get("image_metadata", {})
        return [TextContent(type="text", text=json.dumps(summary)), ImageContent(type="image", data=encoded, mimeType="image/jpeg")]
    return _annotate_task_guidance(task)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_task_logs(task_id: str, after_seq: int = 0, limit: int = 100) -> dict[str, Any]:
    """Retrieve bounded streaming log chunks and progress for an owned task."""
    return _api(
        "GET",
        f"/v1/tasks/{quote(task_id, safe='')}/logs?after_seq={max(0, int(after_seq))}&limit={max(1, min(int(limit), 500))}",
    )


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_tasks(
    status: str | None = None,
    target_node: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """List recent tasks and statuses visible to the authenticated client."""
    params = [f"limit={max(1, min(int(limit), 200))}"]
    if status:
        params.append(f"status={quote(status, safe='')}")
    if target_node:
        params.append(f"target_node={quote(target_node, safe='')}")
    return _api("GET", f"/v1/tasks?{'&'.join(params)}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_deployments(limit: int = 10) -> dict[str, Any]:
    """List non-sensitive Oracle control-plane and release deployment statuses (requires nodes:read)."""
    return _api("GET", f"/v1/deployments?limit={max(1, min(int(limit), 50))}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def cancel_task(task_id: str) -> dict[str, Any]:
    """Request cancellation of a pending, queued, or running task (requires tasks:approve)."""
    return _api("POST", f"/v1/tasks/{quote(task_id, safe='')}/cancel")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_cloud_providers() -> dict[str, Any]:
    """List registered cloud providers, connection lifecycle states, and sync metadata."""
    return _api("GET", "/v1/cloud/providers")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_cloud_resources(
    provider: str | None = None,
    resource_type: str | None = None,
) -> dict[str, Any]:
    """Query the central Coneale cloud resource inventory across providers."""
    params = []
    if provider:
        params.append(f"provider={quote(provider, safe='')}")
    if resource_type:
        params.append(f"resource_type={quote(resource_type, safe='')}")
    suffix = f"?{'&'.join(params)}" if params else ""
    return _api("GET", f"/v1/cloud/resources{suffix}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def cloud_cli_status(run_auth_check: bool = True) -> dict[str, Any]:
    """Check installation, PATH availability, and auth state of cloud CLIs (wrangler, render, gh, gcloud, oci, vercel, turso, neonctl)."""
    return _api("GET", f"/v1/cloud/cli-status?run_auth_check={'true' if run_auth_check else 'false'}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def sync_cloud_provider(provider: str) -> dict[str, Any]:
    """Synchronize resource inventory, functional readiness, and unambiguous config recovery for an enrolled cloud provider."""
    return _api("POST", f"/v1/cloud/providers/{quote(provider, safe='')}/sync")



# Study tasks use the existing worker router and user-context runtime.
_STUDY_LAUNCHER = "import os,sys; from pathlib import Path; p=Path.home()/'.local/share/coneale-study/venv/bin/python'; s=Path.home()/'.hermes-pi/skills/study-notes/scripts/study.py'; os.execv(str(p),[str(p),str(s),*sys.argv[1:]])"
_STUDY_READ = {"jobs","workflow","resources","probe","status","search","read_page","figures","preview","figure_preview","prompt","read_section","artifact"}
_STUDY_WRITE = {"extract_office_figure","advance","review_section","prepare","crop","ocr","write_section","validate","package"}

def _select_study_node() -> str:
    """Prefer the existing study workspace and require known study runtime elsewhere."""
    listing = _api("GET", "/v1/nodes")
    nodes = listing.get("nodes", [])
    # The existing Pi installer predates study capability heartbeats. Preserve
    # its online workspace while worker installations are upgraded independently.
    existing_study_worker = select_worker(nodes, preferred_node="pi5")
    if existing_study_worker is not None:
        return existing_study_worker["node_id"]
    eligible = select_worker(nodes, required_capabilities=["study"])
    if eligible is not None:
        return eligible["node_id"]
    raise RuntimeError("NO_ELIGIBLE_WORKER: No online worker has the study runtime")


def _study_task(action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action not in _STUDY_READ | _STUDY_WRITE or not isinstance(args,dict):
        raise ValueError("Unknown study action")
    scopes=set(_request_identity()["scopes"])
    required={"terminal:execute","files:read"}
    if action in _STUDY_WRITE:
        required.add("files:write")
    if not required <= scopes:
        raise PermissionError("Study requires existing terminal and appropriate file scopes")
    encoded=json.dumps(args,ensure_ascii=False,separators=(",",":"))
    if len(encoded)>14000:
        raise ValueError("Study request too large; paginate or append section chunks")
    return submit_task(_select_study_node(),"exec",{"argv":["python3","-c",_STUDY_LAUNCHER,action,encoded],"timeout":120})

@server.tool()
def study_resume(job_id: str | None = None) -> dict[str, Any]:
    """List persisted jobs or retrieve the exact next step for a known job. Continue until delivery or a genuine blocker."""
    return _study_task("workflow" if job_id else "jobs", {"job_id":job_id} if job_id else {})

@server.tool()
def study_advance(job_id: str) -> dict[str, Any]:
    """Run one deterministic pending OCR or packaging step; returns the next model action without generating content."""
    return _study_task("advance",{"job_id":job_id})

@server.tool()
def study_review_section(job_id: str, topic_index: int, evidence: list[str], checks: dict[str,bool], issues: list[str]) -> dict[str, Any]:
    """Record an actual source-grounded semantic review, tied to the current revision. Never mark unreviewed material as passed."""
    return _study_task("review_section",{"job_id":job_id,"topic_index":topic_index,"evidence":evidence,"checks":checks,"issues":issues})

@server.tool()
def study_list_resources() -> dict[str, Any]:
    """List user-supplied academic files in the trusted worker inbox. Poll study_result/get_task."""
    return _study_task("resources",{})

@server.tool()
def study_prepare_sources(title: str, topics: list[str], sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Create a private module job from exact syllabus topics and selected PDF/source page ranges. Poll result."""
    return _study_task("prepare",{"title":title,"topics":topics,"sources":sources})

@server.tool()
def study_inspect_sources(action: Literal["probe","search","read_page","figures","preview","figure_preview","ocr","read_section"], arguments: dict[str, Any]) -> dict[str, Any]:
    """Inspect supplied materials, search/read source pages, preview diagrams or OCR a scanned PDF page. See study-notes workflow."""
    return _study_task(action,arguments)

@server.tool()
def study_extract_figures(job_id: str, source_id: str, page: int, bbox: list[float], caption: str) -> dict[str, Any]:
    """Extract a verified original figure region in PDF points, with provenance and local Markdown reference."""
    return _study_task("crop",{"job_id":job_id,"source_id":source_id,"page":page,"bbox":bbox,"caption":caption})

@server.tool()
def study_extract_office_figure(job_id: str, source_id: str, page: int, media_id: str, caption: str) -> dict[str, Any]:
    """Preserve an original embedded PNG/JPEG discovered in the selected Office source page."""
    return _study_task("extract_office_figure",{"job_id":job_id,"source_id":source_id,"page":page,"media_id":media_id,"caption":caption})

@server.tool()
def study_get_generation_packet(job_id: str) -> dict[str, Any]:
    """Return the exact job topics and available prompt/learn guidance. The active model writes the notes, not this tool."""
    return _study_task("prompt",{"job_id":job_id})

@server.tool()
def study_submit_section(job_id: str, topic_index: int, markdown: str, append: bool=False) -> dict[str, Any]:
    """Write one model-generated topic section with exact syllabus H1, source references and managed figures."""
    return _study_task("write_section",{"job_id":job_id,"topic_index":topic_index,"markdown":markdown,"append":append})

@server.tool()
def study_validate_notes(job_id: str) -> dict[str, Any]:
    """Check structural coverage, references and image hashes. A separate source-grounded semantic review is required."""
    return _study_task("validate",{"job_id":job_id})

@server.tool()
def study_package_notes(job_id: str, allow_partial: bool=False) -> dict[str, Any]:
    """Package validated Markdown and referenced image files into an integrity-checked ZIP."""
    return _study_task("package",{"job_id":job_id,"allow_partial":allow_partial})

@server.tool()
def study_get_job(job_id: str, figure_offset: int=0, figure_limit: int=20) -> dict[str, Any]:
    """Get a study job's selected sources, figures, progress and artifact readiness."""
    return _study_task("status",{"job_id":job_id,"figure_offset":figure_offset,"figure_limit":figure_limit})

@server.tool()
def study_read_artifact(job_id: str, offset: int=0, limit: int=12000) -> dict[str, Any]:
    """Retrieve bounded base64 ZIP chunks; verify full SHA-256 after reassembly."""
    return _study_task("artifact",{"job_id":job_id,"offset":offset,"limit":limit})

@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def study_result(task_id: str) -> list[TextContent | ImageContent]:
    """Read an authorized study task result, including an actual MCP image for PDF preview."""
    scopes=set(_request_identity()["scopes"])
    if not {"terminal:execute","files:read"} <= scopes:
        raise PermissionError("Study result requires terminal and file read scopes")
    task=_api("GET",f"/v1/tasks/{quote(task_id,safe='')}")
    argv=(task.get("payload") or {}).get("argv")
    target_node = task.get("target_node")
    if not target_node or is_control_plane_node_id(target_node) or task.get("operation")!="exec" or not isinstance(argv,list) or len(argv)!=5 or argv[:3]!=["python3","-c",_STUDY_LAUNCHER] or argv[3] not in _STUDY_READ|_STUDY_WRITE:
        raise ValueError("Not a study task")
    if task.get("status")!="completed":
        return [TextContent(type="text",text=json.dumps({"task_id":task_id,"status":task.get("status"),"error":task.get("error"),"result":task.get("result")}))]
    data=json.loads(task["result"]["stdout"])
    if argv[3] in {"preview","figure_preview"}:
        encoded=data.pop("base64",None)
        if data.get("mime")!="image/jpeg" or not isinstance(encoded,str) or len(encoded)>24000 or not base64.b64decode(encoded,validate=True).startswith(b"\xff\xd8"):
            raise ValueError("Invalid study preview")
        return [TextContent(type="text",text=json.dumps(data)),ImageContent(type="image",data=encoded,mimeType="image/jpeg")]
    return [TextContent(type="text",text=json.dumps(data,ensure_ascii=False))]


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def query_context(query: str, limit: int = 10) -> dict[str, Any]:
    """Search explicitly indexed personal context and infrastructure documentation."""
    result = _api("POST", "/v1/context/query", {"query": query, "limit": limit})
    q = query.lower()
    skills = []
    for words, names in [
        ("bug fix error failure debug", ("systematic-debugging",)),
        ("code coding develop software deploy test engineering cloud render github cloudflare vercel", ("ponytail", "superpowers-tdd", "superpowers-verification", "coneale-project-audit")),
        ("beeper message chat whatsapp telegram", ("beeper-cli",)),
        ("design ui ux frontend interface animation motion", ("impeccable", "claude-design", "coneale-motion-design")),
        ("study notes syllabus textbook exam module", ("study-notes",)),
    ]:
        if any(re.search(r"\b" + re.escape(word) + r"\w*\b", q) for word in words.split()):
            for n in names:
                if not any(item["name"] == n for item in skills):
                    skills.append({"name": n, "document_id": "shared-skill:" + n})
    if not any(item["name"] == "shared-context" for item in skills):
        skills.insert(0, {"name": "shared-context", "document_id": "shared-skill:shared-context"})
    result["bootstrap"] = {
        "owner_document": "owner-soul",
        "skills": skills,
        "discovery_hints": {
            "owner_preferences": "read_context_document(document_id='owner-soul') or read_owner_soul",
            "capability_inventory": "client_capabilities, list_nodes, list_integrations",
            "workflows": "read_workflow_checkpoint / save_workflow_checkpoint (when exposed by client)",
        },
        "next_step": "Read owner and relevant skill documents before work; resume owned execution checkpoints.",
        "memory_policy": "With explicit standing owner consent, save verified decisions, milestones and blockers during work via remember_context; no raw chats, secrets or source contents.",
    }
    return result


_TOOL_SCOPE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "list_nodes": ("nodes:read",),
    "get_node_status": ("nodes:read",),
    "preview_worker_placement": ("nodes:read",),
    "submit_task": ("terminal:execute",),
    "browser_start": ("terminal:execute",),
    "browser_fetch": ("terminal:execute",),
    "browser_action": ("terminal:execute",),
    "desktop_action": ("terminal:execute",),
    "desktop_plan": ("terminal:execute",),
    "file_action": ("files:read",),
    "file_transfer": (),
    "node_registration": ("nodes:admin",),
    "ssh_node_action": ("nodes:read",),
    "desktop_result": ("terminal:execute",),
    "list_shared_capabilities": (),
    "discover_addons": (),
    "read_shared_skill": ("context:read",),
    "read_owner_soul": ("context:read",),
    "get_task": (),
    "get_task_logs": ("terminal:execute",),
    "list_tasks": ("terminal:execute",),
    "list_deployments": ("nodes:read",),
    "cancel_task": ("tasks:approve",),
    "list_cloud_providers": ("nodes:read",),
    "list_cloud_resources": ("nodes:read",),
    "cloud_cli_status": ("nodes:read",),
    "sync_cloud_provider": ("deploy:execute",),
    "study_resume": ("terminal:execute", "files:read"),
    "study_advance": ("terminal:execute", "files:read", "files:write"),
    "study_review_section": ("terminal:execute", "files:read", "files:write"),
    "study_list_resources": ("terminal:execute", "files:read"),
    "study_prepare_sources": ("terminal:execute", "files:read", "files:write"),
    "study_inspect_sources": ("terminal:execute", "files:read"),
    "study_extract_figures": ("terminal:execute", "files:read"),
    "study_extract_office_figure": ("terminal:execute", "files:read", "files:write"),
    "study_get_generation_packet": ("terminal:execute", "files:read"),
    "study_submit_section": ("terminal:execute", "files:read", "files:write"),
    "study_validate_notes": ("terminal:execute", "files:read", "files:write"),
    "study_package_notes": ("terminal:execute", "files:read", "files:write"),
    "study_get_job": ("terminal:execute", "files:read"),
    "study_read_artifact": ("terminal:execute", "files:read"),
    "study_result": ("terminal:execute", "files:read"),
    "query_context": ("context:read",),
    "client_capabilities": (),
    "read_context_document": ("context:read",),
    "remember_context": ("context:write",),
    "save_workflow_checkpoint": ("context:write",),
    "read_workflow_checkpoint": ("context:read",),
    "list_integrations": (),
    "read_integration": ("beeper:read",),
    "write_integration": ("integrations:write",),
    "box_health_probe": ("box:execute",),
    "list_native_conversations": ("sessions:read",),
    "read_native_conversation": ("sessions:read",),
}


@lru_cache(maxsize=1)
def _server_schema_version() -> str:
    tools = sorted(server._tool_manager.list_tools(), key=lambda tool: tool.name)
    manifest = [{
        "name": tool.name,
        "description": tool.description,
        "input": tool.parameters,
        "scopes": _TOOL_SCOPE_REQUIREMENTS[tool.name],
    } for tool in tools]
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def client_capabilities() -> dict[str, Any]:
    """Inspect authenticated identity, granted scopes, tool availability, and placement policy."""
    identity = auth_identity_var.get() or _api("GET", "/v1/auth/me")
    scopes = set(identity.get("scopes") or [])
    client_type = identity.get("client_type")
    tool_names = [tool.name for tool in server._tool_manager.list_tools()]
    permitted_tools: list[str] = []
    requires_auth: dict[str, list[str]] = {}
    for name in tool_names:
        req = _TOOL_SCOPE_REQUIREMENTS.get(name, ())
        # read_integration can use beeper:read, box:read, or integrations:read; write_integration uses beeper:write or integrations:write
        if name == "read_integration":
            ok = bool(scopes & {"beeper:read", "box:read", "integrations:read"})
            missing = [] if ok else ["beeper:read|box:read|integrations:read"]
        elif name == "write_integration":
            ok = bool(scopes & {"beeper:write", "integrations:write"})
            missing = [] if ok else ["beeper:write|integrations:write"]
        else:
            missing = [s for s in req if s not in scopes]
            ok = not missing
        if ok:
            permitted_tools.append(name)
        else:
            requires_auth[name] = missing

    missing_priv_scopes = [s for s in ("services:manage", "terminal:execute") if s not in scopes]
    if missing_priv_scopes:
        requires_auth["admin_exec/package_manage/remote_ssh_admin"] = missing_priv_scopes

    policy_excluded: dict[str, str] = {}
    if "deploy:execute" not in scopes:
        policy_excluded["owner_maintenance"] = "Requires deploy:execute and Telegram approval"
    if "tasks:approve" not in scopes:
        policy_excluded["cancel_task"] = "Requires tasks:approve"

    temporarily_unavailable: dict[str, Any] = {
        "offline_nodes": [],
        "unready_providers": [],
        "status": "not_checked",
        "worker_health_tool": "list_nodes",
        "provider_health_tool": "list_cloud_providers",
    }

    compat_info = protocol_compat_var.get() or {
        "latest_supported": LATEST_PROTOCOL_VERSION,
        "supported_versions": sorted(SUPPORTED_PROTOCOL_VERSIONS),
        "client_header": None,
        "negotiated_header": None,
        "header_mapped_to_latest": False,
    }
    return {
        **identity,
        "server_tool_count": len(tool_names),
        "server_tools": tool_names,
        "server_schema_version": _server_schema_version(),
        "advertised_tools": tool_names,
        "external_manifest_status": "unknown",
        "permitted_tool_count": len(permitted_tools),
        "permitted_tools": permitted_tools,
        "requires_additional_authorization": requires_auth,
        "policy_excluded_tools": policy_excluded,
        "temporarily_unavailable": temporarily_unavailable,
        "protocol_negotiation": compat_info,
        "execution_placement": PLACEMENT_POLICY,
        "connector_sync_guidance": (
            "If an external client shows only an older cached subset (for example 13 tools and 12 scopes), "
            "OAuth Reconnect alone reuses the cached connector manifest. Trigger Connector Refresh "
            "(or recreate the connector) so the client re-reads protected-resource scopes and tools/list."
        ),
        "owner_policy": (
            "At the start of relevant work, use read_owner_soul if it is exposed by this client; "
            "otherwise use read_context_document(document_id='owner-soul'). Current user intent, "
            "system constraints, granted scopes, and independent approvals take precedence."
        ),
        "addon_discovery": (
            "Use discover_addons(query) only when it is present in this client's tool list. "
            "Otherwise use query_context for the reviewed skill/catalog reference and "
            "read_context_document for the selected skill. Server registration alone does not "
            "mean a cached client tool list includes a tool."
        ),
    }


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_context_document(document_id: str, offset: int = 0, limit: int = 12000) -> dict[str, Any]:
    """Read a bounded page of an indexed memory record. Continue only if next_offset is present."""
    if not 0 <= offset <= 1_000_000 or not 1 <= limit <= 12000:
        raise ValueError("Invalid pagination")
    if document_id == "owner-soul":
        doc = read_owner_soul()
        body = doc["owner_preferences"]
        return {"document_id": document_id, "title": "Owner SOUL", "source": doc["source"],
                "body": body[offset:offset+limit], "offset": offset, "total_chars": len(body),
                "next_offset": offset+limit if offset+limit < len(body) else None}
    if document_id.startswith("shared-skill:"):
        doc = read_shared_skill(document_id.split(":", 1)[1], offset=offset, limit=limit)
        return {"document_id": document_id, "title": doc["name"], "source": "reviewed shared skill",
                "body": doc["text"], "offset": offset, "next_offset": doc["next_offset"]}
    return _api("GET", f"/v1/context/documents/{quote(document_id, safe='')}?offset={offset}&limit={limit}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def remember_context(
    title: str,
    body: str,
    owner_confirmed: bool = False,
    kind: str = "memory",
    visibility: Literal["owner_shared", "project_shared", "client_private"] = "owner_shared",
    project: str = "",
) -> dict[str, Any]:
    """Save a concise, owner-approved project fact, decision or selected conversation summary.
    Defaults to owner_shared for cross-client continuity; choose client_private only for session-only content.
    Never store raw chat dumps, secrets or private material that is not needed for the project.
    owner_confirmed is an assertion of the owner's consent, not a server-side approval."""
    if not owner_confirmed:
        raise ValueError("Require explicit owner consent for this record or a standing consent covering selective project checkpoints")
    payload: dict[str, Any] = {
        "title": title,
        "body": body,
        "kind": kind,
        "owner_confirmed": owner_confirmed,
        "visibility": visibility,
    }
    if project:
        payload["project"] = project
    return _api("POST", "/v1/context/remember", payload)


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False))
def save_workflow_checkpoint(workflow_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Persist compact workflow progress with an expected revision. Defaults to owner_shared so authorized agents can resume it; use visibility='client_private' only for session-specific work."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", workflow_id):
        raise ValueError("Invalid workflow id")
    return _api("POST", f"/v1/context/workflows/{quote(workflow_id, safe='')}", record)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_workflow_checkpoint(workflow_id: str) -> dict[str, Any]:
    """Resume a client-private or owner-shared workflow checkpoint without exposing other users' work."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", workflow_id):
        raise ValueError("Invalid workflow id")
    return _api("GET", f"/v1/context/workflows/{quote(workflow_id, safe='')}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_integrations() -> dict[str, Any]:
    """Discover explicitly owner-enabled, scoped upstream MCP integrations, functional health, and approved tool schemas."""
    identity = _request_identity()
    result = available_integrations(set(identity["scopes"]), include_live_health=True, probe_if_stale=False)
    result["integrations"].extend(list_custom_integrations(identity))
    return result


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def read_integration(integration: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Invoke an allowlisted read-only Oracle Beeper CLI or upstream MCP operation.
    Use list_integrations first. This route cannot send messages or change chats."""
    identity = await asyncio.to_thread(_request_identity)
    if integration.startswith("custom-"):
        return await call_custom_integration(identity,integration,tool,arguments)
    return await call_readonly(integration, tool, arguments, set(identity["scopes"]), owner_client_id=identity.get("client_id"))


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_deployments(limit: int = 10) -> dict[str, Any]:
    """List non-sensitive Oracle control-plane and release deployment statuses (requires nodes:read)."""
    return _api("GET", f"/v1/deployments?limit={max(1, min(int(limit), 50))}")


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def write_integration(integration: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Invoke a separately owner-enabled integration write operation.

    Custom MCP writes require integrations:write and a matching per-client
    tool grant in the central registry. Beeper continues to require its own
    independently owner-issued beeper:write grant.
    """
    identity = await asyncio.to_thread(_request_identity)
    if integration.startswith("custom-"):
        return await call_custom_integration(identity,integration,tool,arguments,mode="write")
    if integration != "beeper":
        raise PermissionError("Integration does not expose an authorized write operation")
    return await call_beeper_write(tool, arguments, set(identity["scopes"]), owner_client_id=identity.get("client_id"))


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def box_health_probe(command: str) -> dict[str, Any]:
    """Run a fixed, non-mutating health command on the existing hermes Box.

    Requires box:execute. Arbitrary shell and file mutation are intentionally
    not exposed; sensitive operations need an independent owner approval path.
    """
    identity = await asyncio.to_thread(_request_identity)
    return await call_box_probe(command, set(identity["scopes"]))


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_native_conversations(offset: int = 0, limit: int = 20) -> dict[str, Any]:
    """List native Hermes session metadata, including platform and Telegram sessions.

    Requires the separately granted sessions:read scope. Titles and message
    content are private data and are returned only to explicitly scoped clients.
    """
    identity = _request_identity()
    if "sessions:read" not in set(identity["scopes"]):
        raise PermissionError("Native session history scope required")
    return _list_native_conversations(offset, limit)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def read_native_conversation(session_id: str, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    """Read a bounded page of native conversation messages without modifying the session."""
    identity = _request_identity()
    if "sessions:read" not in set(identity["scopes"]):
        raise PermissionError("Native session history scope required")
    return _read_native_conversation(session_id, offset, limit)


class PersonalAIBearerMiddleware:
    """Authenticate incoming Streamable HTTP MCP clients with API-issued tokens (pure ASGI)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        challenge = 'Bearer resource_metadata="https://relay-gcp.bchbenjamin.in/.well-known/oauth-protected-resource/pi/mcp/mcp"'
        auth_headers = {"WWW-Authenticate": challenge}
        authorization = ""
        has_session = False
        for key, val in scope.get("headers") or ():
            lower = key.lower()
            if lower == b"authorization" and not authorization:
                authorization = val.decode("latin-1")
            elif lower == b"mcp-session-id":
                has_session = True
        if not authorization.startswith("Bearer "):
            resp = JSONResponse({"error": "Bearer token required"}, status_code=401, headers=auth_headers)
            await resp(scope, receive, send)
            return
        token = authorization[7:].strip()
        if not token:
            resp = JSONResponse({"error": "Bearer token required"}, status_code=401, headers=auth_headers)
            await resp(scope, receive, send)
            return
        identity_data: dict[str, Any] | None = None
        request_id = uuid.uuid4().hex
        auth_start = time.monotonic()
        auth_status = 503
        try:
            client = _async_auth_client()
            response = await client.get(
                f"{API_URL}/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            auth_status = response.status_code
            if response.status_code == 503:
                resp = JSONResponse(
                    {"error": "Personal AI authorization service unavailable"},
                    status_code=503,
                )
                await resp(scope, receive, send)
                return
            if response.status_code != 200:
                resp = JSONResponse(
                    {"error": "Invalid Personal AI API credential"},
                    status_code=401,
                    headers=auth_headers,
                )
                await resp(scope, receive, send)
                return
            identity_data = response.json()
        except httpx.HTTPError:
            resp = JSONResponse(
                {"error": "Personal AI API authentication service unavailable"},
                status_code=503,
            )
            await resp(scope, receive, send)
            return
        finally:
            logger.info(
                "mcp_auth request_id=%s auth_ms=%.1f upstream_status=%s",
                request_id, (time.monotonic() - auth_start) * 1000, auth_status,
            )

        response_status: int | None = None

        async def _tracking_send(message):
            nonlocal response_status
            if message.get("type") == "http.response.start":
                response_status = message.get("status")
                if response_status == 400:
                    protocol = protocol_compat_var.get() or {}
                    logger.info(
                        "mcp_http_400 request_id=%s protocol=%s has_session=%s",
                        request_id, protocol.get("client_header"), has_session,
                    )
            await send(message)

        reset_request_id = request_id_var.set(request_id)
        reset_tok = api_token_var.set(token)
        reset_id = auth_identity_var.set(identity_data)
        try:
            await self.app(scope, receive, _tracking_send)
        finally:
            auth_identity_var.reset(reset_id)
            api_token_var.reset(reset_tok)
            request_id_var.reset(reset_request_id)


class _ServerDiscoverMiddleware:
    """Handle non-standard client discovery probes (e.g. ChatGPT server/discover) cleanly after auth."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "POST" or scope.get("path") != "/mcp":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        total = 0
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body_part = message.get("body", b"")
            total += len(body_part)
            chunks.append(body_part)
            more = message.get("more_body", False)
            if total > 65536 and more:
                break
        raw = b"".join(chunks)
        if not more:
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("method") == "server/discover":
                logger.info(
                    "mcp_unsupported_method method=server/discover request_id=%s",
                    request_id_var.get(),
                )
                resp = JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": parsed.get("id"),
                        "error": {"code": -32601, "message": "Method not found: server/discover"},
                    },
                    status_code=200,
                )
                await resp(scope, receive, send)
                return

        sent_initial = False

        async def _replay_receive():
            nonlocal sent_initial
            if not sent_initial:
                sent_initial = True
                return {"type": "http.request", "body": raw, "more_body": more}
            return await receive()

        await self.app(scope, _replay_receive, send)


class _ProtocolCompatMiddleware:
    """Adapt newer dated MCP-Protocol-Version headers onto the highest implemented version and record negotiation telemetry."""

    def __init__(self, app):
        self.app = app
        self._supported = set(SUPPORTED_PROTOCOL_VERSIONS)
        self._latest = max(self._supported) if self._supported else LATEST_PROTOCOL_VERSION
        self._fallback = self._latest.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            headers = []
            changed = False
            raw_ver = None
            mapped_ver = None
            for k, v in scope.get("headers") or ():
                if k.lower() == b"mcp-protocol-version":
                    ver = v.decode("latin-1").strip()
                    raw_ver = "invalid"
                    mapped_ver = None
                    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", ver):
                        try:
                            date.fromisoformat(ver)
                        except ValueError:
                            pass
                        else:
                            raw_ver = ver
                            if ver in self._supported:
                                mapped_ver = ver
                            elif ver > self._latest:
                                headers.append((k, self._fallback))
                                mapped_ver = self._latest
                                changed = True
                                continue
                headers.append((k, v))
            if changed:
                scope = {**scope, "headers": headers}
            tok = protocol_compat_var.set({
                "latest_supported": self._latest,
                "supported_versions": sorted(self._supported),
                "client_header": raw_ver,
                "negotiated_header": mapped_ver,
                "header_mapped_to_latest": changed,
            })
            try:
                await self.app(scope, receive, send)
            finally:
                protocol_compat_var.reset(tok)
            return
        await self.app(scope, receive, send)


def main() -> None:
    transport = os.environ.get("PAI_MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        token = os.environ.get("PAI_API_TOKEN")
        if not token:
            raise SystemExit("PAI_API_TOKEN is required for stdio transport")
        reset = api_token_var.set(token)
        try:
            server.run(transport="stdio")
        finally:
            api_token_var.reset(reset)
    elif transport == "streamable-http":
        async def _beeper_health_route(request):
            try:
                identity = await asyncio.to_thread(_request_identity)
            except Exception:
                return JSONResponse({"error": "Authentication required"}, status_code=401)
            scopes = set(identity.get("scopes") or [])
            if not scopes.intersection({"nodes:read", "beeper:read", "beeper:write"}):
                return JSONResponse({"error": "Insufficient scope for integration health"}, status_code=403)
            run_probe = request.query_params.get("probe") in {"1", "true", "yes"}
            status = await asyncio.to_thread(beeper_health_status, run_probe=run_probe)
            return JSONResponse(status)

        app = server.streamable_http_app()
        app.router.routes.insert(0, Route("/beeper/health", _beeper_health_route, methods=["GET"]))
        app.add_middleware(_ServerDiscoverMiddleware)
        app.add_middleware(PersonalAIBearerMiddleware)
        uvicorn.run(
            _ProtocolCompatMiddleware(app),
            host=os.environ.get("PAI_MCP_HOST", "127.0.0.1"),
            port=int(os.environ.get("PAI_MCP_PORT", "8765")),
            log_level=os.environ.get("PAI_LOG_LEVEL", "info"),
        )
    else:
        raise SystemExit("PAI_MCP_TRANSPORT must be 'stdio' or 'streamable-http'")


if __name__ == "__main__":
    main()
