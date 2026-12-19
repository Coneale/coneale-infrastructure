"""Exercise mixed calls over MCP Streamable HTTP with synthetic upstreams."""

import asyncio
import json
from threading import Lock
import time

import httpx

from pai_mcp import server as mcp


def test_mixed_transport_calls_overlap_and_keep_request_identity(monkeypatch):
    lock = Lock()
    active = peak = 0

    class Auth:
        async def get(self, url, *, headers):
            client_id = headers["Authorization"].removeprefix("Bearer ")
            if client_id == "bad-token":
                return httpx.Response(401, json={"detail": "Invalid"})
            return httpx.Response(200, json={
                "client_id": client_id, "scopes": ["context:read", "beeper:read", "terminal:execute"],
            })

    def fake_api(method, path, payload=None):
        nonlocal active, peak
        if path.startswith("/v1/tasks/") and "wait_seconds=" in path:
            time.sleep(0.15)
            return {"task_id": "task_wait", "status": "completed", "operation": "exec"}
        assert path == "/v1/context/query"
        token = mcp.api_token_var.get()
        assert token == mcp.auth_identity_var.get()["client_id"]
        assert token == payload["query"]
        assert mcp.request_id_var.get()
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.015)
        finally:
            with lock:
                active -= 1
        return {"results": []}

    monkeypatch.setattr(mcp, "_async_auth_client", Auth)
    monkeypatch.setattr(mcp, "_api", fake_api)
    monkeypatch.setattr(mcp, "_SYNC_TOOL_QUEUE_TIMEOUT", 0.05)
    monkeypatch.setattr(
        mcp,
        "custom_integrations_snapshot",
        lambda identity: ([], {"status": "ready_empty", "configured": True, "visible_count": 0, "error_code": None}),
    )
    monkeypatch.setattr(mcp, "available_integrations", lambda scopes, **kwargs: {"integrations": []})

    async def run():
        app = mcp.server.streamable_http_app()
        app.add_middleware(mcp._ServerDiscoverMiddleware)
        app.add_middleware(mcp.PersonalAIBearerMiddleware)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8765",
            ) as client:
                missing = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert missing.status_code == 401
                assert "resource_metadata=" in missing.headers.get("www-authenticate", "")

                rejected = await client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer bad-token"},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                )
                assert rejected.status_code == 401

                async def call(index, name, args=None, token=None):
                    tok = token or f"test-client-{index}"
                    call_args = args if args is not None else ({"query": tok} if name == "query_context" else {})
                    response = await client.post(
                        "/mcp", headers={
                            "Authorization": f"Bearer {tok}",
                            "Accept": "application/json, text/event-stream",
                        },
                        json={
                            "jsonrpc": "2.0", "id": index, "method": "tools/call",
                            "params": {
                                "name": name,
                                "arguments": call_args,
                            },
                        },
                    )
                    assert response.status_code == 200
                    message = next(
                        json.loads(line[6:]) for line in response.text.splitlines()
                        if line.startswith("data: ")
                    )
                    assert message["id"] == index
                    assert "error" not in message
                    assert not message["result"].get("isError"), message
                    if name == "client_capabilities":
                        assert message["result"]["structuredContent"]["client_id"] == tok

                names = ("query_context", "client_capabilities", "list_integrations", "query_context")
                for concurrency in (1, 2, 4, 8):
                    for offset in range(0, 32, concurrency):
                        await asyncio.gather(*(
                            call(offset + i, names[(offset + i) % len(names)])
                            for i in range(concurrency)
                        ))
                await asyncio.gather(*(call(i, "query_context") for i in range(16)))

                # 10 concurrent blocking get_task(wait_seconds=1) calls exceed _SYNC_TOOL_CONCURRENCY (8)
                # and exceed _SYNC_TOOL_QUEUE_TIMEOUT (0.05s) yet must not starve fast tools.
                waits = [call(200 + i, "get_task", {"task_id": f"task_{i}", "wait_seconds": 1}) for i in range(10)]
                fast = [
                    call(300, "client_capabilities", {}),
                    call(301, "query_context", {"query": "test-client-301"}, token="test-client-301"),
                ]
                await asyncio.gather(*waits, *fast)

    asyncio.run(run())
    assert peak == 8
