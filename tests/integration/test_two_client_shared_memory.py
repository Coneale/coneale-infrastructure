"""Mandatory two-client acceptance suite for cross-client shared memory,
workflow continuity, client-private isolation, revocation, and Pi-offline operation.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.storage import SQLiteStore, get_store
from personal_ai_api.auth import middleware
from personal_ai_api.server.app import app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def _service(args: list[str], env: dict[str, str], port: int):
    proc = subprocess.Popen(
        [sys.executable, *args],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail(f"Isolated service exited prematurely: {args}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail(f"Isolated service timed out starting: {args}")
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _tool_json(result) -> dict:
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


def test_two_client_shared_memory_and_isolation_end_to_end(tmp_path):
    """12-part end-to-end two-client acceptance test over real Streamable HTTP MCP + API, with Pi offline."""
    api_port = _free_port()
    mcp_port = _free_port()
    while mcp_port == api_port:
        mcp_port = _free_port()

    db_path = tmp_path / "two-client.sqlite3"
    owner_soul = tmp_path / "SOUL.md"
    owner_soul.write_text("# Owner SOUL\nShared memory works across clients for the same owner.\n", encoding="utf-8")

    # Seed SQLite before columns exist or directly with store, including Pi marked offline
    # and a legacy-style migrated external-brain record + an admin-indexed project record.
    store = SQLiteStore(str(db_path))
    store.register_node(
        {"node_id": "pi5", "hostname": "raspberrypi", "architecture": "aarch64", "ram_mb": 4096, "tier": "primary_worker"},
        "node-secret-offline",
    )
    stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with store.connect() as db:
        db.execute("UPDATE nodes SET last_seen=? WHERE node_id='pi5'", (stale,))
        # Simulate pre-migration owner record with owner_shared default
        db.execute(
            "INSERT INTO context_documents(document_id, title, body, source, updated_at) VALUES(?,?,?,?,?)",
            (
                "doc_04c5356098572864",
                "Owner preference - shared brain-independent Hermes memory",
                "Synthetic legacy record representing standing shared owner memory.",
                "external-brain:oauth-legacy:memory:04c5356098572864",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    # Re-open SQLiteStore to trigger backfill on existing legacy row
    store = SQLiteStore(str(db_path))
    with store.connect() as db:
        migrated = db.execute(
            "SELECT origin_client_id, owner_identity, visibility FROM context_documents WHERE document_id='doc_04c5356098572864'"
        ).fetchone()
    assert migrated["origin_client_id"] == "oauth-legacy"
    assert migrated["owner_identity"] == "owner"
    assert migrated["visibility"] == "owner_shared"

    admin_tok = store.issue_token("admin-seeder", "admin", "owner", set(ADMIN_SCOPES))
    client_a_tok = store.issue_token(
        "oauth-client-alpha", "external-brain", "hermes-owner",
        {"context:read", "context:write", "nodes:read"},
    )
    client_b_tok = store.issue_token(
        "oauth-client-beta", "external-brain", "hermes-owner",
        {"context:read", "context:write", "nodes:read"},
    )
    no_read_tok = store.issue_token(
        "oauth-no-read", "external-brain", "hermes-owner",
        {"context:write", "nodes:read"},
    )
    no_write_tok = store.issue_token(
        "oauth-no-write", "external-brain", "hermes-owner",
        {"context:read", "nodes:read"},
    )
    other_user_tok = store.issue_token(
        "oauth-other-user", "external-brain", "different-user",
        {"context:read", "context:write"},
    )

    # Seed project_shared + restricted documents as admin
    project_doc_id = store.add_document(
        "Coneale Sprint Architecture Note",
        "Synthetic shared project context visible to both owner clients.",
        source="docs/coneale-project.md",
        owner_identity="owner",
        origin_client_id="admin-seeder",
        visibility="project_shared",
        project="coneale",
    )
    restricted_doc_id = store.add_document(
        "Restricted Internal Executor Secret Reference",
        "Synthetic admin-only operational note not exposed to external brains.",
        source="admin/internal.md",
        owner_identity="owner",
        origin_client_id="admin-seeder",
        visibility="restricted",
    )

    env = dict(
        os.environ,
        PAI_DB_PATH=str(db_path),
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
    mcp_url = f"http://127.0.0.1:{mcp_port}/mcp"
    api_url = f"http://127.0.0.1:{api_port}"

    async def call_mcp(token: str, fn):
        async with streamablehttp_client(
            mcp_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
            sse_read_timeout=10,
            httpx_client_factory=lambda **kw: httpx.AsyncClient(**kw, trust_env=False),
        ) as (read, send, _):
            async with ClientSession(read, send) as session:
                await session.initialize()
                return await fn(session)

    with _service(["-m", "uvicorn", "personal_ai_api.server.app:app", "--host", "127.0.0.1", "--port", str(api_port)], env, api_port):
        with _service(["-m", "pai_mcp.server"], env, mcp_port):
            async def scenario():
                # Confirm Pi is genuinely offline for this central test
                nodes_a = _tool_json(await call_mcp(client_a_tok, lambda s: s.call_tool("list_nodes", {})))
                pi_row = next(n for n in nodes_a["nodes"] if n["node_id"] == "pi5")
                assert pi_row["status"] == "offline"

                # 1. Client A saves a synthetic owner_shared record and a client_private record
                async def step_a_save(s):
                    shared = await s.call_tool(
                        "remember_context",
                        {
                            "title": "Synthetic Client A Milestone",
                            "body": "UniqueTokenAlphaShared9182 recorded cleanly.",
                            "owner_confirmed": True,
                            "visibility": "owner_shared",
                        },
                    )
                    assert not shared.isError, shared.content
                    priv = await s.call_tool(
                        "remember_context",
                        {
                            "title": "Synthetic Client A Private Session Note",
                            "body": "PrivateOnlyTokenAlpha7731 must remain isolated.",
                            "owner_confirmed": True,
                            "visibility": "client_private",
                        },
                    )
                    assert not priv.isError, priv.content
                    wf_shared = await s.call_tool(
                        "save_workflow_checkpoint",
                        {
                            "workflow_id": "cross-client-wf",
                            "record": {
                                "revision": 0,
                                "objective": "Cross-client shared workflow test",
                                "status": "running",
                                "completed": ["step-a"],
                                "pending": ["step-b"],
                                "next_action": "Client B resumes step-b",
                                "visibility": "owner_shared",
                            },
                        },
                    )
                    assert not wf_shared.isError, wf_shared.content
                    wf_priv = await s.call_tool(
                        "save_workflow_checkpoint",
                        {
                            "workflow_id": "private-client-a-wf",
                            "record": {
                                "revision": 0,
                                "objective": "Private workflow A",
                                "status": "running",
                                "visibility": "client_private",
                            },
                        },
                    )
                    assert not wf_priv.isError, wf_priv.content
                    return (
                        _tool_json(shared)["document_id"],
                        _tool_json(priv)["document_id"],
                    )

                doc_a_id, doc_priv_id = await call_mcp(client_a_tok, step_a_save)

                # 2-4, 6-9. Client B queries, reads exact docs, saves its own shared memory,
                # retrieves project_shared, legacy doc, skills/soul, resumes shared workflow,
                # and is denied client_private & restricted docs.
                async def step_b_verify_and_write(s):
                    # 2. Query Client A's shared memory
                    q = _tool_json(await s.call_tool("query_context", {"query": "UniqueTokenAlphaShared9182"}))
                    assert doc_a_id in {r["document_id"] for r in q["results"]}
                    assert q["bootstrap"]["owner_document"] == "owner-soul"

                    # 3. Read exact Client A shared record + legacy preserved record
                    read_a = _tool_json(await s.call_tool("read_context_document", {"document_id": doc_a_id}))
                    assert read_a["body"] == "UniqueTokenAlphaShared9182 recorded cleanly."
                    assert read_a["origin_client_id"] == "oauth-client-alpha"
                    read_legacy = _tool_json(await s.call_tool("read_context_document", {"document_id": "doc_04c5356098572864"}))
                    assert "standing shared owner memory" in read_legacy["body"]

                    # 4. Client B saves another shared memory record
                    saved_b = await s.call_tool(
                        "remember_context",
                        {
                            "title": "Synthetic Client B Milestone",
                            "body": "UniqueTokenBetaShared4455 saved from Client B.",
                            "owner_confirmed": True,
                            "visibility": "owner_shared",
                        },
                    )
                    assert not saved_b.isError, saved_b.content
                    doc_b_id = _tool_json(saved_b)["document_id"]

                    # 6. Project-shared context
                    proj_q = _tool_json(await s.call_tool("query_context", {"query": "Coneale Sprint Architecture"}))
                    assert project_doc_id in {r["document_id"] for r in proj_q["results"]}

                    # 7. Discover shared skills (and owner-soul guidance)
                    caps = _tool_json(await s.call_tool("client_capabilities", {}))
                    assert "read_shared_skill" in caps["permitted_tools"]
                    skill_doc = _tool_json(await s.call_tool("read_context_document", {"document_id": "shared-skill:ponytail", "limit": 120}))
                    assert skill_doc["document_id"] == "shared-skill:ponytail"

                    # 8. Resume explicitly shared workflow checkpoint and advance revision 1 -> 2
                    wf = _tool_json(await s.call_tool("read_workflow_checkpoint", {"workflow_id": "cross-client-wf"}))
                    assert wf["record"]["completed"] == ["step-a"]
                    assert wf["origin_client_id"] == "oauth-client-alpha"
                    wf_resumed = await s.call_tool(
                        "save_workflow_checkpoint",
                        {
                            "workflow_id": "cross-client-wf",
                            "record": {
                                "revision": wf["record"]["revision"],
                                "objective": wf["record"]["objective"],
                                "status": "completed",
                                "completed": ["step-a", "step-b"],
                                "pending": [],
                                "next_action": "none",
                                "visibility": "owner_shared",
                            },
                        },
                    )
                    assert not wf_resumed.isError, wf_resumed.content
                    assert _tool_json(wf_resumed)["revision"] == 2

                    # 9. Client-private and restricted records remain hidden/denied
                    priv_q = _tool_json(await s.call_tool("query_context", {"query": "PrivateOnlyTokenAlpha7731"}))
                    assert priv_q["results"] == []
                    priv_read = await s.call_tool("read_context_document", {"document_id": doc_priv_id})
                    assert priv_read.isError
                    restricted_q = _tool_json(await s.call_tool("query_context", {"query": "Restricted Internal Executor"}))
                    assert restricted_q["results"] == []
                    restricted_read = await s.call_tool("read_context_document", {"document_id": restricted_doc_id})
                    assert restricted_read.isError
                    priv_wf_read = await s.call_tool("read_workflow_checkpoint", {"workflow_id": "private-client-a-wf"})
                    assert priv_wf_read.isError
                    return doc_b_id

                doc_b_id = await call_mcp(client_b_tok, step_b_verify_and_write)

                # 5 & 6. Client A discovers Client B's record, sees resumed workflow rev 2, and reads project doc
                async def step_a_confirms_b(s):
                    q = _tool_json(await s.call_tool("query_context", {"query": "UniqueTokenBetaShared4455"}))
                    assert doc_b_id in {r["document_id"] for r in q["results"]}
                    proj_read = _tool_json(await s.call_tool("read_context_document", {"document_id": project_doc_id}))
                    assert "both owner clients" in proj_read["body"]
                    wf = _tool_json(await s.call_tool("read_workflow_checkpoint", {"workflow_id": "cross-client-wf"}))
                    assert wf["record"]["revision"] == 2
                    assert wf["record"]["status"] == "completed"
                    assert wf["origin_client_id"] == "oauth-client-beta"

                await call_mcp(client_a_tok, step_a_confirms_b)

                # Unrelated user cannot read Client A/B owner-shared records
                async def other_user_isolated(s):
                    q = _tool_json(await s.call_tool("query_context", {"query": "UniqueTokenAlphaShared9182"}))
                    assert q["results"] == []
                    r = await s.call_tool("read_context_document", {"document_id": doc_a_id})
                    assert r.isError

                await call_mcp(other_user_tok, other_user_isolated)

                # 10 & 11. Scope enforcement: missing context:read or context:write rejected
                async def check_no_read(s):
                    q = await s.call_tool("query_context", {"query": "UniqueTokenAlphaShared9182"})
                    assert q.isError
                    r = await s.call_tool("read_context_document", {"document_id": doc_a_id})
                    assert r.isError

                await call_mcp(no_read_tok, check_no_read)

                async def check_no_write(s):
                    w = await s.call_tool(
                        "remember_context",
                        {"title": "Blocked", "body": "no write scope", "owner_confirmed": True},
                    )
                    assert w.isError

                await call_mcp(no_write_tok, check_no_write)

                return doc_a_id, doc_priv_id, doc_b_id

            doc_a_id, doc_priv_id, doc_b_id = asyncio.run(scenario())

            # Cleanup synthetic records via supported DELETE API endpoints
            with httpx.Client(trust_env=False, timeout=5) as http:
                h_a = {"Authorization": f"Bearer {client_a_tok}"}
                h_b = {"Authorization": f"Bearer {client_b_tok}"}
                h_adm = {"Authorization": f"Bearer {admin_tok}"}
                # Client B cannot delete Client A's client_private doc or admin's restricted doc
                assert http.delete(f"{api_url}/v1/context/documents/{doc_priv_id}", headers=h_b).status_code == 403
                assert http.delete(f"{api_url}/v1/context/documents/{restricted_doc_id}", headers=h_b).status_code == 403
                # Client A & B clean up synthetic records cleanly
                assert http.delete(f"{api_url}/v1/context/documents/{doc_a_id}", headers=h_a).status_code == 200
                assert http.delete(f"{api_url}/v1/context/documents/{doc_priv_id}", headers=h_a).status_code == 200
                assert http.delete(f"{api_url}/v1/context/documents/{doc_b_id}", headers=h_b).status_code == 200
                assert http.delete(f"{api_url}/v1/context/documents/{project_doc_id}", headers=h_adm).status_code == 200
                assert http.delete(f"{api_url}/v1/context/documents/{restricted_doc_id}", headers=h_adm).status_code == 200
                assert http.delete(f"{api_url}/v1/context/workflows/cross-client-wf", headers=h_b).status_code == 200
                assert http.delete(f"{api_url}/v1/context/workflows/private-client-a-wf", headers=h_a).status_code == 200
                assert http.get(f"{api_url}/v1/context/documents/{doc_a_id}", headers=h_a).status_code == 404
                assert http.get(f"{api_url}/v1/context/workflows/cross-client-wf", headers=h_b).status_code == 404

                # 12. Revocation immediately prevents subsequent access on API & MCP
                assert store.revoke_client("oauth-client-beta") >= 1
                assert http.post(f"{api_url}/v1/context/query", headers=h_b, json={"query": "legacy"}).status_code == 401
                assert http.post(mcp_url, headers=h_b, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401


def test_legacy_conversation_backfill_stays_private_but_new_conversation_summary_defaults_shared(tmp_path, monkeypatch):
    import sqlite3
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app

    db_path = tmp_path / "legacy-conv-isolation.sqlite3"
    # Simulate a pre-migration database containing both :memory: and :conversation: rows.
    with sqlite3.connect(db_path) as db:
        db.execute(
            """CREATE TABLE context_documents (
                document_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                source TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        db.execute(
            "INSERT INTO context_documents VALUES ('doc_1111111111111111', 'Legacy Memory', 'Shared mem body 881', 'external-brain:cli-alpha:memory:abc', '2026-12-01T00:00:00Z')"
        )
        db.execute(
            "INSERT INTO context_documents VALUES ('doc_2222222222222222', 'Legacy Conv', 'Secret chat body 992', 'external-brain:cli-alpha:conversation:def', '2026-12-01T00:00:00Z')"
        )

    monkeypatch.setenv("PAI_DB_PATH", str(db_path))
    store = SQLiteStore(str(db_path))
    with store.connect() as db:
        rows = {
            r["document_id"]: dict(r)
            for r in db.execute(
                "SELECT document_id, origin_client_id, owner_identity, visibility FROM context_documents"
            ).fetchall()
        }
    assert rows["doc_1111111111111111"]["origin_client_id"] == "cli-alpha"
    assert rows["doc_1111111111111111"]["visibility"] == "owner_shared"
    assert rows["doc_2222222222222222"]["origin_client_id"] == "cli-alpha"
    assert rows["doc_2222222222222222"]["visibility"] == "client_private"

    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    tok_a = store.issue_token("cli-alpha", "external-brain", "owner", {"context:read", "context:write"})
    tok_b = store.issue_token("cli-beta", "external-brain", "owner", {"context:read", "context:write"})
    try:
        with TestClient(app) as client:
            h_a = {"Authorization": f"Bearer {tok_a}"}
            h_b = {"Authorization": f"Bearer {tok_b}"}
            # New owner-approved conversation summaries default to owner_shared.
            saved = client.post(
                "/v1/context/remember",
                headers=h_a,
                json={"title": "Conv Note", "body": "Private conv payload 774", "kind": "conversation", "owner_confirmed": True},
            )
            assert saved.status_code == 200
            assert saved.json()["visibility"] == "owner_shared"
            conv_id = saved.json()["document_id"]
            assert client.get(f"/v1/context/documents/{conv_id}", headers=h_a).status_code == 200
            assert client.get(f"/v1/context/documents/{conv_id}", headers=h_b).status_code == 200
            assert client.get("/v1/context/documents/doc_2222222222222222", headers=h_b).status_code == 404
            assert client.get("/v1/context/documents/doc_1111111111111111", headers=h_b).status_code == 200
    finally:
        middleware.token_manager.store = prev
