"""Opt-in federation of existing MCP services, without model inference."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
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

_WRITE_GUIDANCE = ("Reauthorize the interactive client with owner-approved beeper:write, "
                   "then verify send_message in list_integrations. Keep Tasks read-only.")

BOX_PROBES = frozenset({"hostname", "uptime", "uname -m", "free -m"})


def available_integrations(scopes: set[str]) -> dict[str, Any]:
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
        integrations.append({"name": "beeper", "configured": ready,
                             "write_guidance": None if can_write else _WRITE_GUIDANCE,
                             "transport": "restricted-oracle-cli", "allowed_tools": sorted(allowed),
                             "status": "ready" if ready else "executor_not_installed"})
    return {"integrations": integrations}


def _beeper_executor_ready() -> bool:
    return (_BEEPER_KEY.is_file() and _BEEPER_KNOWN_HOSTS.is_file()
            and os.access(_BEEPER_KEY, os.R_OK) and os.access(_BEEPER_KNOWN_HOSTS, os.R_OK))


def _call_beeper_cli(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call the forced-command Beeper CLI adapter on the Oracle Beeper VM.

    The controller sends a JSON request over SSH stdin. Its key is restricted
    server-side to the adapter; no caller-controlled command or URL is passed.
    """
    from integrations.beeper.cli_executor import READ_TOOLS, WRITE_TOOLS, RequestError, command
    if tool not in READ_TOOLS | WRITE_TOOLS:
        raise PermissionError("Beeper tool is not on the reviewed CLI allowlist")
    if not isinstance(arguments, dict):
        raise ValueError("Beeper arguments must be an object")
    # Validate the full field set locally before sending it. The remote wrapper
    # repeats all checks and maps the request to fixed CLI argv.
    command(tool, arguments)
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
    try:
        result = subprocess.run(argv, input=encoded, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                                timeout=(_BEEPER_SSH_TIMEOUT_SECONDS
                                         if tool in _BEEPER_READ_TIMEOUT_TOOLS
                                         else _BEEPER_QUICK_TIMEOUT_SECONDS),
                                check=False,
                                env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        raise RuntimeError("Oracle Beeper operation timed out") from None
    except OSError:
        raise RuntimeError("Oracle Beeper executor could not be started") from None
    if result.returncode or len(result.stdout) > _BEEPER_EXECUTOR_MAX:
        raise RuntimeError("Oracle Beeper executor is unavailable")
    try:
        response = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("Oracle Beeper executor returned invalid JSON") from None
    if not isinstance(response, dict) or response.get("ok") is not True:
        error = response.get("error", {}) if isinstance(response, dict) else {}
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        if code in {"invalid_argument", "forbidden", "unauthorized", "idempotency_conflict",
                    "operation_uncertain", "cancelled", "timeout", "beeper_operation_failed", "invalid_cli_response", "result_too_large"} and isinstance(message, str):
            raise RequestError(code, message)
        raise RuntimeError("Oracle Beeper CLI request failed")
    return response["result"]


async def call_readonly(name: str, tool: str, arguments: dict[str, Any], scopes: set[str]) -> dict[str, Any]:
    if name == "beeper":
        if "beeper:read" not in scopes:
            raise PermissionError("Beeper read scope required")
        if tool not in _BEEPER_READ_TOOLS:
            raise PermissionError("Tool is not on the Beeper read-only allowlist")
        result = await asyncio.to_thread(_call_beeper_cli, tool, arguments)
        return {"integration": "beeper", "tool": tool, "result": result}
    if name not in SERVICES:
        raise ValueError("Unknown integration")
    url, token_env, scope, tools = SERVICES[name]
    if scope not in scopes:
        raise PermissionError("Integration scope required")
    if tool not in tools:
        raise PermissionError("Tool is not on the read-only allowlist")
    return await _call_upstream_mcp(name, url, token_env, tool, arguments)


async def call_beeper_write(tool: str, arguments: dict[str, Any], scopes: set[str]) -> dict[str, Any]:
    """Invoke a bounded Beeper write tool only for an owner-granted write scope."""
    if "beeper:write" not in scopes:
        raise PermissionError(_WRITE_GUIDANCE)
    if tool not in _BEEPER_WRITE_TOOLS:
        raise PermissionError("Tool is not on the Beeper write allowlist")
    result = await asyncio.to_thread(_call_beeper_cli, tool, arguments)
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
        with httpx.Client(trust_env=False,follow_redirects=False,timeout=httpx.Timeout(60,connect=2)) as client:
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

def list_custom_integrations(identity):
    if not set(identity.get("scopes",[])).intersection({"integrations:read","context:read"}) or not Path("/etc/personal-ai/mcp-registry-broker-token").is_file():
        return []
    try:
        result=_custom_registry_request(identity,"list")
        if not isinstance(result,list):raise ValueError("Invalid custom registry inventory")
        return result
    except (RuntimeError,ValueError):
        return []

async def call_custom_integration(identity,name,tool,arguments,mode="read"):
    if mode not in {"read","write"}:
        raise ValueError("Invalid integration operation")
    if mode=="read" and not set(identity.get("scopes", [])).intersection({"integrations:read","context:read"}):
        raise PermissionError("This client has not been granted integrations:read")
    if mode=="write" and "integrations:write" not in set(identity.get("scopes", [])):
        raise PermissionError("This client has not been granted integrations:write")
    return await asyncio.to_thread(_custom_registry_request,identity,"call",{"name":name,"tool":tool,"arguments":arguments,"mode":mode})
