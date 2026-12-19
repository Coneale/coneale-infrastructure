"""Opt-in federation of existing MCP services, without model inference."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import subprocess
import threading
import time
import httpx
from typing import Any
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

# Never accept caller-supplied URLs, headers, commands, or upstream tool aliases.
SERVICES = {
    "box": ("https://mcp.box.simular.ai/mcp", "PAI_BOX_MCP_TOKEN", "box:read", frozenset({"box_list"})),
}

# Keep the OAuth-scoped registry aligned with the actual fixed-argv adapter.
# Importing these names does not execute the CLI or load any credentials.
from integrations.beeper.cli_executor import READ_TOOLS as _BEEPER_READ_TOOLS
from integrations.beeper.cli_executor import WRITE_TOOLS as _BEEPER_WRITE_TOOLS
_BEEPER_DESTINATION = "ubuntu@10.0.1.152"
_BEEPER_KEY = Path(os.environ.get("CONEALE_BEEPER_SSH_KEY", "/etc/personal-ai/beeper_cli_key"))
_BEEPER_KNOWN_HOSTS = Path(os.environ.get("CONEALE_BEEPER_SSH_KNOWN_HOSTS", "/etc/personal-ai/beeper_known_hosts"))
_BEEPER_EXECUTOR_MAX = 10 * 1024 * 1024
_BEEPER_READ_TIMEOUT_TOOLS = _BEEPER_READ_TOOLS
_BEEPER_SSH_TIMEOUT_SECONDS = 90
_BEEPER_QUICK_TIMEOUT_SECONDS = 70
_BEEPER_PROBE_TIMEOUT_SECONDS = 15
_BEEPER_PROBE_CACHE_TTL_SECONDS = 120.0
_BEEPER_MAX_CONCURRENCY = 2
_BEEPER_SEMAPHORE = threading.BoundedSemaphore(_BEEPER_MAX_CONCURRENCY)
_BEEPER_METRICS_LOCK = threading.Lock()
_BEEPER_METRICS: dict[str, Any] = {
    "state": "unknown",
    "last_checked_at": None,
    "last_probe_monotonic": 0.0,
    "last_latency_ms": None,
    "recent_latencies_ms": deque(maxlen=20),
    "recent_outcomes": deque(maxlen=20),
    "last_error_code": None,
    "last_error": None,
    "account_count": None,
}

BOX_PROBES = frozenset({"hostname", "uptime", "uname -m", "free -m"})


def _record_beeper_metric(
    *,
    ok: bool,
    latency_ms: float,
    error_code: str | None = None,
    error_message: str | None = None,
    account_count: int | None = None,
) -> None:
    with _BEEPER_METRICS_LOCK:
        _BEEPER_METRICS["last_checked_at"] = datetime.now(timezone.utc).isoformat()
        _BEEPER_METRICS["last_latency_ms"] = round(latency_ms, 2)
        _BEEPER_METRICS["recent_latencies_ms"].append(round(latency_ms, 2))
        _BEEPER_METRICS["recent_outcomes"].append(bool(ok))
        if account_count is not None:
            _BEEPER_METRICS["account_count"] = account_count
        if ok:
            _BEEPER_METRICS["last_error_code"] = None
            _BEEPER_METRICS["last_error"] = None
            _BEEPER_METRICS["state"] = (
                "connected_degraded" if latency_ms >= 5000.0 else "connected_operational"
            )
        else:
            _BEEPER_METRICS["last_error_code"] = error_code or "unavailable"
            _BEEPER_METRICS["last_error"] = error_message
            _BEEPER_METRICS["state"] = {
                "unauthorized": "authentication_required",
                "timeout": "timed_out",
                "rate_limited": "rate_limited",
                "unavailable": "unreachable",
                "upstream_sync_delayed": "upstream_sync_delayed",
            }.get(error_code or "", "connected_degraded")


def _beeper_telemetry_snapshot() -> dict[str, Any]:
    with _BEEPER_METRICS_LOCK:
        latencies = list(_BEEPER_METRICS["recent_latencies_ms"])
        outcomes = list(_BEEPER_METRICS["recent_outcomes"])
        error_rate = (
            round(sum(1 for ok in outcomes if not ok) / len(outcomes), 3)
            if outcomes
            else None
        )
        avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else None
        return {
            "state": _BEEPER_METRICS["state"],
            "last_checked_at": _BEEPER_METRICS["last_checked_at"],
            "last_latency_ms": _BEEPER_METRICS["last_latency_ms"],
            "avg_latency_ms": avg_latency,
            "recent_error_rate": error_rate,
            "recent_sample_count": len(outcomes),
            "last_error_code": _BEEPER_METRICS["last_error_code"],
            "last_error": _BEEPER_METRICS["last_error"],
            "account_count": _BEEPER_METRICS["account_count"],
        }


def _beeper_ssh_call(tool: str, arguments: dict[str, Any], *, timeout_seconds: int) -> dict[str, Any]:
    from integrations.beeper.cli_executor import RequestError
    encoded = json.dumps({"tool": tool, "arguments": arguments}, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    if len(encoded) > _BEEPER_EXECUTOR_MAX:
        raise ValueError("Beeper request exceeds the transfer limit")
    if not _beeper_executor_ready():
        raise RuntimeError("Oracle Beeper CLI executor is not installed")
    argv = ["/usr/bin/ssh", "-T", "-p", "22", "-i", str(_BEEPER_KEY),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
            "-o", "UserKnownHostsFile=" + str(_BEEPER_KNOWN_HOSTS),
            _BEEPER_DESTINATION]
    acquired = _BEEPER_SEMAPHORE.acquire(timeout=timeout_seconds)
    if not acquired:
        raise RequestError("rate_limited", "Beeper executor concurrency limit reached")
    t0 = time.monotonic()
    try:
        result = subprocess.run(argv, input=encoded, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                                timeout=timeout_seconds,
                                check=False,
                                env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        _record_beeper_metric(
            ok=False,
            latency_ms=(time.monotonic() - t0) * 1000.0,
            error_code="timeout",
            error_message="Oracle Beeper operation timed out",
        )
        raise RuntimeError("Oracle Beeper operation timed out") from None
    except OSError:
        _record_beeper_metric(
            ok=False,
            latency_ms=(time.monotonic() - t0) * 1000.0,
            error_code="unavailable",
            error_message="Oracle Beeper executor could not be started",
        )
        raise RuntimeError("Oracle Beeper executor could not be started") from None
    finally:
        _BEEPER_SEMAPHORE.release()

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if result.returncode or len(result.stdout) > _BEEPER_EXECUTOR_MAX:
        _record_beeper_metric(
            ok=False,
            latency_ms=elapsed_ms,
            error_code="unavailable",
            error_message="Oracle Beeper executor is unavailable",
        )
        raise RuntimeError("Oracle Beeper executor is unavailable")
    try:
        response = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        _record_beeper_metric(
            ok=False,
            latency_ms=elapsed_ms,
            error_code="unavailable",
            error_message="Oracle Beeper executor returned invalid JSON",
        )
        raise RuntimeError("Oracle Beeper executor returned invalid JSON") from None
    if not isinstance(response, dict) or response.get("ok") is not True:
        error = response.get("error", {}) if isinstance(response, dict) else {}
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        _record_beeper_metric(
            ok=False,
            latency_ms=elapsed_ms,
            error_code=code if isinstance(code, str) else "unavailable",
            error_message=message if isinstance(message, str) else "Oracle Beeper CLI request failed",
        )
        if code in {"invalid_argument", "forbidden", "unauthorized", "idempotency_conflict",
                    "operation_uncertain", "timeout", "result_too_large", "rate_limited",
                    "unavailable", "not_found"} and isinstance(message, str):
            raise RequestError(code, message)
        raise RuntimeError("Oracle Beeper CLI request failed")
    res = response["result"]
    acct_count = res.get("account_count") if isinstance(res, dict) and isinstance(res.get("account_count"), int) else None
    _record_beeper_metric(ok=True, latency_ms=elapsed_ms, account_count=acct_count)
    return res


def beeper_health_status(*, run_probe: bool = False, probe_if_stale: bool = True) -> dict[str, Any]:
    """Return functional Beeper health, latency, and recent error metrics."""
    if not _beeper_executor_ready():
        return {
            "configured": False,
            "state": "executor_not_installed",
            "transport": "restricted-oracle-cli",
            "latency_ms": None,
            "avg_latency_ms": None,
            "recent_error_rate": None,
            "last_checked_at": None,
            "last_error": "Oracle Beeper SSH executor key is not installed",
        }
    now = time.monotonic()
    with _BEEPER_METRICS_LOCK:
        cache_fresh = (
            _BEEPER_METRICS["last_checked_at"] is not None
            and now - _BEEPER_METRICS["last_probe_monotonic"] < _BEEPER_PROBE_CACHE_TTL_SECONDS
        )
    if run_probe or (probe_if_stale and not cache_fresh):
        try:
            res = _beeper_ssh_call("health_probe", {}, timeout_seconds=_BEEPER_PROBE_TIMEOUT_SECONDS)
            with _BEEPER_METRICS_LOCK:
                _BEEPER_METRICS["last_probe_monotonic"] = time.monotonic()
                if isinstance(res, dict) and res.get("status") in {"connected_operational", "connected_degraded"}:
                    _BEEPER_METRICS["state"] = res["status"]
        except Exception:
            with _BEEPER_METRICS_LOCK:
                _BEEPER_METRICS["last_probe_monotonic"] = time.monotonic()
    snap = _beeper_telemetry_snapshot()
    return {
        "configured": True,
        "transport": "restricted-oracle-cli",
        "state": snap["state"],
        "latency_ms": snap["last_latency_ms"],
        "avg_latency_ms": snap["avg_latency_ms"],
        "recent_error_rate": snap["recent_error_rate"],
        "recent_sample_count": snap["recent_sample_count"],
        "account_count": snap["account_count"],
        "last_checked_at": snap["last_checked_at"],
        "last_error_code": snap["last_error_code"],
        "last_error": snap["last_error"],
    }


def available_integrations(
    scopes: set[str], *, include_live_health: bool = False, probe_if_stale: bool = True
) -> dict[str, Any]:
    integrations = []
    for name, (_, token_env, read_scope, read_tools) in SERVICES.items():
        can_read = read_scope in scopes
        can_write = False
        if not can_read and not can_write:
            continue
        allowed_tools = set(read_tools) if can_read else set()
        if can_write:
            allowed_tools.update(_BEEPER_WRITE_TOOLS)
        integrations.append({
            "name": name,
            "configured": bool(os.environ.get(token_env)),
            "allowed_tools": sorted(allowed_tools),
        })
    can_read = "beeper:read" in scopes
    can_write = "beeper:write" in scopes
    if can_read or can_write:
        ready = _beeper_executor_ready()
        allowed = set(_BEEPER_READ_TOOLS) if can_read else set()
        if can_write:
            allowed.update(_BEEPER_WRITE_TOOLS)
        entry: dict[str, Any] = {
            "name": "beeper",
            "configured": ready,
            "transport": "restricted-oracle-cli",
            "allowed_tools": sorted(allowed),
            "status": "ready" if ready else "executor_not_installed",
        }
        if include_live_health and ready:
            health = beeper_health_status(probe_if_stale=probe_if_stale)
            entry["status"] = health["state"]
            entry["health"] = health
        integrations.append(entry)
    return {"integrations": integrations}


def _beeper_executor_ready() -> bool:
    return (_BEEPER_KEY.is_file() and _BEEPER_KNOWN_HOSTS.is_file()
            and os.access(_BEEPER_KEY, os.R_OK) and os.access(_BEEPER_KNOWN_HOSTS, os.R_OK))


_BEEPER_ARTIFACT_TOOLS = frozenset({
    "stage_attachment", "stage_chat_export", "read_artifact_chunk", "cleanup_artifact",
    "begin_artifact_upload", "upload_artifact_chunk", "send_artifact",
})


def _call_beeper_cli(tool: str, arguments: dict[str, Any], *, owner_client_id: str | None = None) -> dict[str, Any]:
    """Call the forced-command Beeper CLI adapter on the Oracle Beeper VM.

    The controller sends a JSON request over SSH stdin. Its key is restricted
    server-side to the adapter; no caller-controlled command or URL is passed.
    Safe idempotent read operations retry once after a short jittered backoff on
    transient unavailability/timeouts; write operations never retry automatically.
    """
    from integrations.beeper.cli_executor import READ_TOOLS, WRITE_TOOLS, RequestError, command
    if tool not in READ_TOOLS | WRITE_TOOLS:
        raise PermissionError("Beeper tool is not on the reviewed CLI allowlist")
    if not isinstance(arguments, dict):
        raise ValueError("Beeper arguments must be an object")
    forwarded = dict(arguments)
    if tool in _BEEPER_ARTIFACT_TOOLS:
        forwarded.pop("owner_client_id", None)
        if owner_client_id:
            forwarded["owner_client_id"] = owner_client_id
    command(tool, forwarded)
    readonly = tool in READ_TOOLS
    timeout_seconds = _BEEPER_SSH_TIMEOUT_SECONDS if readonly else _BEEPER_QUICK_TIMEOUT_SECONDS
    attempts = 2 if readonly else 1
    for attempt in range(attempts):
        try:
            return _beeper_ssh_call(tool, forwarded, timeout_seconds=timeout_seconds)
        except RequestError as exc:
            if not readonly or attempt + 1 >= attempts or exc.code not in {"timeout", "unavailable"}:
                raise
            time.sleep(0.25 + random.uniform(0.05, 0.2))
        except RuntimeError as exc:
            msg = str(exc).lower()
            retryable = readonly and ("unavailable" in msg or "timed out" in msg) and "not installed" not in msg
            if not retryable or attempt + 1 >= attempts:
                raise
            time.sleep(0.25 + random.uniform(0.05, 0.2))
    raise RuntimeError("Oracle Beeper CLI request failed")


async def call_readonly(
    name: str, tool: str, arguments: dict[str, Any], scopes: set[str], *, owner_client_id: str | None = None
) -> dict[str, Any]:
    if name == "beeper":
        if "beeper:read" not in scopes:
            raise PermissionError("Beeper read scope required")
        if tool not in _BEEPER_READ_TOOLS:
            raise PermissionError("Tool is not on the Beeper read-only allowlist")
        result = await asyncio.to_thread(_call_beeper_cli, tool, arguments, owner_client_id=owner_client_id)
        return {"integration": "beeper", "tool": tool, "result": result}
    if name not in SERVICES:
        raise ValueError("Unknown integration")
    url, token_env, scope, tools = SERVICES[name]
    if scope not in scopes:
        raise PermissionError("Integration scope required")
    if tool not in tools:
        raise PermissionError("Tool is not on the read-only allowlist")
    return await _call_upstream_mcp(name, url, token_env, tool, arguments)


async def call_beeper_write(
    tool: str, arguments: dict[str, Any], scopes: set[str], *, owner_client_id: str | None = None
) -> dict[str, Any]:
    """Invoke a bounded Beeper write tool only for an owner-granted write scope."""
    if "beeper:write" not in scopes:
        raise PermissionError("Beeper write scope required")
    if tool not in _BEEPER_WRITE_TOOLS:
        raise PermissionError("Tool is not on the Beeper write allowlist")
    result = await asyncio.to_thread(_call_beeper_cli, tool, arguments, owner_client_id=owner_client_id)
    return {"integration": "beeper", "tool": tool, "result": result}


async def _call_upstream_mcp(name: str, url: str, token_env: str, tool: str,
                             arguments: dict[str, Any]) -> dict[str, Any]:
    encoded_arguments = json.dumps(arguments, ensure_ascii=False).encode()
    # Beeper supports small file attachments; keep its upload payload bounded
    # to the documented ~7 MB cap while all other federated arguments stay tiny.
    max_argument_bytes = 8 * 1024 * 1024 if name == "beeper" and tool == "upload_file" else 8192
    if len(encoded_arguments) > max_argument_bytes:
        raise ValueError("Integration arguments exceed the allowed size limit")
    token = os.environ.get(token_env)
    if not token:
        raise RuntimeError("Integration not configured")
    try:
        async with asyncio.timeout(35):
            async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}, timeout=15, sse_read_timeout=30, httpx_client_factory=lambda **kw: httpx.AsyncClient(**kw, trust_env=False, follow_redirects=False)) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    discovery = await session.list_tools()
                    if tool not in {t.name for t in discovery.tools}:
                        raise ValueError("Tool unavailable on installed upstream")
                    result = await session.call_tool(tool, arguments)
        payload = result.model_dump(mode="json", exclude_none=True)
        # Only bounded text/structured content; no session IDs, resource handles, or
        # screenshots. Private view URLs are not needed for external box inventory.
        def clean(value):
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items() if k not in {"view_url", "mcp_url", "_meta"}}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value
        structured = payload.get("structuredContent")
        if structured is not None:
            output = clean(structured)
        elif name == "box":
            # Box text may embed private view URLs. Parse JSON or return a clear error.
            output = []
            for item in payload.get("content", []):
                if item.get("type") == "text":
                    output.append(clean(json.loads(item["text"])))
        else:
            output = [item["text"] for item in payload.get("content", []) if item.get("type") == "text"]
        if len(json.dumps(output, ensure_ascii=False).encode()) > 96000:
            raise ValueError("Result too large; narrow the query")
        return {"integration": name, "tool": tool, "is_error": bool(payload.get("isError")), "result": output}
    except (PermissionError, ValueError):
        raise
    except Exception as exc:
        # Do not leak endpoint credentials, raw headers, or remote exception text.
        raise RuntimeError(f"Upstream integration failed ({type(exc).__name__})") from None


async def call_box_probe(command: str, scopes: set[str]) -> dict[str, Any]:
    """Run one fixed non-mutating health probe on the existing Simular Box."""
    if "box:execute" not in scopes:
        raise PermissionError("Box execution scope required")
    if command not in BOX_PROBES:
        raise PermissionError("Only fixed read-only Box health probes are allowed")
    token = os.environ.get("PAI_BOX_MCP_TOKEN")
    if not token:
        raise RuntimeError("Box integration not configured")
    try:
        async with asyncio.timeout(35):
            async with streamablehttp_client(
                SERVICES["box"][0],
                headers={"Authorization": f"Bearer {token}"},
                timeout=15,
                sse_read_timeout=30,
                httpx_client_factory=lambda **kw: httpx.AsyncClient(
                    **kw, trust_env=False, follow_redirects=False
                ),
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    if "shell" not in {tool.name for tool in (await session.list_tools()).tools}:
                        raise ValueError("Box shell tool is unavailable")
                    result = await session.call_tool(
                        "shell", {"box": "hermes", "command": command, "timeout_s": 15}
                    )
        payload = result.model_dump(mode="json", exclude_none=True)
        if payload.get("isError"):
            raise RuntimeError("Box probe failed")
        output = [
            item.get("text", "") for item in payload.get("content", [])
            if item.get("type") == "text"
        ]
        if len(json.dumps(output, ensure_ascii=False).encode("utf-8")) > 4096:
            raise ValueError("Box probe result exceeds the output limit")
        return {"box": "hermes", "command": command, "output": output}
    except (PermissionError, ValueError):
        raise
    except Exception as exc:
        raise RuntimeError(f"Box probe failed ({type(exc).__name__})") from None

def _custom_registry_request(identity, action, payload=None):
    """Private fixed-origin broker. Caller identity comes from the authenticated API."""
    scopes=set(identity.get("scopes", []))
    mode=(payload or {}).get("mode","read")
    if action=="list" or mode=="read":
        if not scopes.intersection({"integrations:read","context:read"}):
            raise PermissionError("Integration read scope required")
    elif mode=="write":
        if "integrations:write" not in scopes:
            raise PermissionError("Integration write scope required")
    else:
        raise ValueError("Unknown integration operation")
    if action not in {"list", "call"}:
        raise ValueError("Unknown registry action")
    token_path=Path("/etc/personal-ai/mcp-registry-broker-token")
    if not token_path.is_file():
        raise RuntimeError("Custom MCP registry is not configured")
    token=token_path.read_text().strip()
    import re
    if not re.fullmatch(r"[a-f0-9]{64}",token):
        raise RuntimeError("Custom registry credential unavailable")
    request={"client_id":identity["client_id"],**(payload or {})}
    if len(json.dumps(request,ensure_ascii=False).encode())>12000:
        raise ValueError("Registry request too large")
    try:
        timeout = (
            httpx.Timeout(1.0, connect=0.25) if action == "list"
            else httpx.Timeout(60.0, connect=2.0)
        )
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client:
            with client.stream("POST","http://127.0.0.1:18086/"+action,json=request,headers={"Authorization":"Bearer "+token}) as response:
                if response.status_code!=200:
                    raise RuntimeError("Custom integration unavailable or not authorized")
                result=bytearray()
                for chunk in response.iter_bytes():
                    result.extend(chunk)
                    if len(result)>96000:raise ValueError("Registry response exceeds limit")
                return json.loads(result)
    except httpx.HTTPError:
        raise RuntimeError("Private custom registry broker unavailable") from None

def custom_integrations_snapshot(identity):
    """Return this client's visible MCP connections and non-secret broker health."""
    scopes = set(identity.get("scopes", []))
    if not scopes.intersection({"integrations:read", "context:read"}):
        return [], {
            "status": "not_authorized",
            "configured": None,
            "visible_count": 0,
            "error_code": "read_scope_missing",
        }

    token_path = Path("/etc/personal-ai/mcp-registry-broker-token")
    if not token_path.is_file():
        return [], {
            "status": "not_configured",
            "configured": False,
            "visible_count": 0,
            "error_code": "broker_token_missing",
        }

    try:
        result = _custom_registry_request(identity, "list")
    except PermissionError:
        return [], {
            "status": "not_authorized",
            "configured": True,
            "visible_count": 0,
            "error_code": "read_scope_missing",
        }
    except RuntimeError:
        return [], {
            "status": "unavailable",
            "configured": True,
            "visible_count": 0,
            "error_code": "broker_unavailable",
        }
    except ValueError:
        return [], {
            "status": "invalid_response",
            "configured": True,
            "visible_count": 0,
            "error_code": "invalid_broker_response",
        }

    if not isinstance(result, list):
        return [], {
            "status": "invalid_response",
            "configured": True,
            "visible_count": 0,
            "error_code": "invalid_broker_response",
        }
    return result, {
        "status": "ready" if result else "ready_empty",
        "configured": True,
        "visible_count": len(result),
        "error_code": None,
    }


def list_custom_integrations(identity):
    rows, _status = custom_integrations_snapshot(identity)
    return rows

async def call_custom_integration(identity,name,tool,arguments,mode="read"):
    if mode not in {"read","write"}:
        raise ValueError("Invalid integration operation")
    if mode=="read" and not set(identity.get("scopes", [])).intersection({"integrations:read","context:read"}):
        raise PermissionError("This client has not been granted integrations:read")
    if mode=="write" and "integrations:write" not in set(identity.get("scopes", [])):
        raise PermissionError("This client has not been granted integrations:write")
    return await asyncio.to_thread(_custom_registry_request,identity,"call",{"name":name,"tool":tool,"arguments":arguments,"mode":mode})
