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
            return httpx.Response(200, json={
                "client_id": client_id, "scopes": ["context:read", "beeper:read"],
            })

    def fake_api(method, path, payload=None):
        nonlocal active, peak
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
    monkeypatch.setattr(mcp, "list_custom_integrations", lambda identity: [])
    monkeypatch.setattr(mcp, "available_integrations", lambda scopes, **kwargs: {"integrations": []})

    async def run():
        app = mcp.server.streamable_http_app()
        app.add_middleware(mcp._ServerDiscoverMiddleware)
        app.add_middleware(mcp.PersonalAIBearerMiddleware)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8765",
            ) as client:
                async def call(index, name):
                    token = f"test-client-{index}"
                    response = await client.post(
                        "/mcp", headers={
                            "Authorization": f"Bearer {token}",
                            "Accept": "application/json, text/event-stream",
                        },
                        json={
                            "jsonrpc": "2.0", "id": index, "method": "tools/call",
                            "params": {
                                "name": name,
                                "arguments": {"query": token} if name == "query_context" else {},
                            },
                        },
                    )
                    assert response.status_code == 200
                    message = next(
                        json.loads(line[6:]) for line in response.text.splitlines()
                        if line.startswith("data: ")
                    )
                    assert message["id"] == index
                    assert not message["result"].get("isError"), message
                    if name == "client_capabilities":
                        assert message["result"]["structuredContent"]["client_id"] == token

                names = ("query_context", "client_capabilities", "list_integrations", "query_context")
                for concurrency in (1, 2, 4, 8):
                    for offset in range(0, 32, concurrency):
                        await asyncio.gather(*(
                            call(offset + i, names[(offset + i) % len(names)])
                            for i in range(concurrency)
                        ))
                await asyncio.gather(*(call(i, "query_context") for i in range(16)))

    asyncio.run(run())
    assert peak == 8
