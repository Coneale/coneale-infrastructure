"""Real MCP Streamable HTTP round trip, with temporary DB and isolated services."""
import asyncio
import importlib.util
import json
from pathlib import Path
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from control_plane.storage import SQLiteStore


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def service(args, env, port):
    process = subprocess.Popen([sys.executable, *args], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail("Isolated service exited before readiness")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("Isolated service did not start")
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def test_external_brain_real_transport(tmp_path):
    api_port, mcp_port = free_port(), free_port()
    while mcp_port == api_port:
        mcp_port = free_port()
    db = tmp_path / "transport.sqlite3"
    store = SQLiteStore(str(db))
    writer = store.issue_token("external-test", "external-brain", "owner", {"context:read", "context:write", "nodes:read", "terminal:execute"})
    reader = store.issue_token("hermes-test", "mcp", "owner", {"context:read"})
    env = dict(os.environ, PAI_DB_PATH=str(db), PAI_BOOTSTRAP_TOKEN="", PAI_API_TOKEN="",
               PAI_API_URL=f"http://127.0.0.1:{api_port}", PAI_MCP_HOST="127.0.0.1",
               PAI_MCP_PORT=str(mcp_port), PAI_MCP_TRANSPORT="streamable-http",
               PAI_HTTP_TRUST_ENV="false", NO_PROXY="127.0.0.1,localhost",
               PAI_BOX_MCP_TOKEN="", PAI_BEEPER_MCP_TOKEN="")
    url = f"http://127.0.0.1:{mcp_port}/mcp"

    async def session_roundtrip(token, write=False, document_id=None):
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}, timeout=5, sse_read_timeout=5, httpx_client_factory=lambda **kw: httpx.AsyncClient(**kw, trust_env=False)) as (read, send, _):
            async with ClientSession(read, send) as session:
                init = await session.initialize()
                assert "query_context" in init.instructions
                names = {t.name for t in (await session.list_tools()).tools}
                assert {"client_capabilities", "remember_context", "read_context_document", "read_integration"} <= names
                identity = await session.call_tool("client_capabilities", {})
                assert not identity.isError
                if write:
                    result = await session.call_tool("remember_context", {"title": "transport proof", "body": "Synthetic external-brain transport test.", "owner_confirmed": True})
                    assert not result.isError, result.content
                    assert result.structuredContent["status"] == "indexed"
                    return result.structuredContent["document_id"]
                result = await session.call_tool("read_context_document", {"document_id": document_id})
                assert not result.isError, result.content
                assert result.structuredContent["body"] == "Synthetic external-brain transport test."
                denied = await session.call_tool("remember_context", {"title": "denied", "body": "synthetic", "owner_confirmed": True})
                assert denied.isError

    with service(["-m", "uvicorn", "personal_ai_api.server.app:app", "--host", "127.0.0.1", "--port", str(api_port)], env, api_port):
        with service(["-m", "pai_mcp.server"], env, mcp_port):
            assert httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, timeout=5, trust_env=False).status_code == 401
            document_id = asyncio.run(session_roundtrip(writer, write=True))
            path = Path(__file__).resolve().parents[2] / "deployment/install/verify-external-brain-mcp.py"
            spec = importlib.util.spec_from_file_location("verify_external_brain", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            asyncio.run(module.verify(writer, url))

        # New MCP process, same private data store.
        with service(["-m", "pai_mcp.server"], env, mcp_port):
            asyncio.run(session_roundtrip(reader, document_id=document_id))


def test_external_brain_tools_schemas_and_workflow_roundtrip(tmp_path):
    api_port, mcp_port = free_port(), free_port()
    while mcp_port == api_port:
        mcp_port = free_port()
    db = tmp_path / "ext-full.sqlite3"
    store = SQLiteStore(str(db))
    token = store.issue_token(
        "external-full-test",
        "external-brain",
        "owner",
        {"context:read", "nodes:read", "terminal:execute"},
    )
    store.register_node(
        {
            "node_id": "pi5",
            "hostname": "raspberrypi",
            "architecture": "aarch64",
            "ram_mb": 4096,
            "tier": "primary_worker",
            "capabilities": ["terminal", "shell", "browser", "graphical"],
        },
        "node-tok",
    )
    store.heartbeat("pi5", {"browser_available": True, "desktop_available": True, "free_disk_mb": 8000})
    env = dict(
        os.environ,
        PAI_DB_PATH=str(db),
        PAI_BOOTSTRAP_TOKEN="",
        PAI_API_TOKEN="",
        PAI_API_URL=f"http://127.0.0.1:{api_port}",
        PAI_MCP_HOST="127.0.0.1",
        PAI_MCP_PORT=str(mcp_port),
        PAI_MCP_TRANSPORT="streamable-http",
        PAI_HTTP_TRUST_ENV="false",
        NO_PROXY="127.0.0.1,localhost",
        PAI_BOX_MCP_TOKEN="",
        PAI_BEEPER_MCP_TOKEN="",
    )
    url = f"http://127.0.0.1:{mcp_port}/mcp"

    async def verify_external():
        async with streamablehttp_client(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
            sse_read_timeout=5,
            httpx_client_factory=lambda **kw: httpx.AsyncClient(**kw, trust_env=False),
        ) as (read, send, _):
            async with ClientSession(read, send) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert len(tools) >= 49
                for tool in tools:
                    assert isinstance(tool.inputSchema, dict) and tool.inputSchema.get("type") == "object"
                caps = (await session.call_tool("client_capabilities", {})).structuredContent
                assert caps["server_tool_count"] == len(tools)
                preview = (
                    await session.call_tool(
                        "preview_worker_placement",
                        {"target_node": "auto", "required_capabilities": ["browser"]},
                    )
                ).structuredContent
                assert preview["selected_node"] == "pi5"
                sub = (
                    await session.call_tool(
                        "submit_task",
                        {"node_id": "auto", "operation": "exec", "payload": {"argv": ["hostname"], "timeout": 10}},
                    )
                ).structuredContent
                polled_res = await session.call_tool("get_task", {"task_id": sub["task_id"]})
                polled = polled_res.structuredContent or json.loads(polled_res.content[0].text)
                assert polled["workflow_classification"] == "QUEUED"

    with service(["-m", "uvicorn", "personal_ai_api.server.app:app", "--host", "127.0.0.1", "--port", str(api_port)], env, api_port):
        with service(["-m", "pai_mcp.server"], env, mcp_port):
            asyncio.run(verify_external())
            # Stateless POST with newer dated MCP-Protocol-Version (e.g. ChatGPT 2026-07-28) must succeed directly without 400 fallback
            compat = httpx.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2026-07-28",
                },
                json={"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "list_nodes", "arguments": {}}},
                timeout=5,
                trust_env=False,
            )
            assert compat.status_code == 200, compat.text
            bad_proto = httpx.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "invalid-proto",
                },
                json={"jsonrpc": "2.0", "id": 100, "method": "tools/list", "params": {}},
                timeout=5,
                trust_env=False,
            )
            assert bad_proto.status_code == 400
            # Unauthenticated server/discover stays 401; authenticated server/discover returns clean JSON-RPC -32601
            assert httpx.post(url, json={"jsonrpc": "2.0", "id": 101, "method": "server/discover", "params": {}}, timeout=5, trust_env=False).status_code == 401
            discover_resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 102, "method": "server/discover", "params": {"_meta": {"io.modelcontextprotocol/probe": {"serverVerification": {}}}}},
                timeout=5,
                trust_env=False,
            )
            assert discover_resp.status_code == 200
            assert discover_resp.json()["error"]["code"] == -32601
