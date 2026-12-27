"""Regression and acceptance tests for Phase 1 asynchronous task lifecycle."""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.storage import get_store
from node_agent.core.agent import NodeAgent
from node_agent.execution.runner import TaskRunner
from personal_ai_api.auth import middleware
from personal_ai_api.server.app import app


def _setup_api(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "pai.sqlite3"))
    store = get_store()
    previous_store = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-cli", "admin", "owner", ADMIN_SCOPES)
    node_token = "node-secret-async"
    store.register_node(
        {
            "node_id": "pi5",
            "hostname": "pi5",
            "architecture": "aarch64",
            "ram_mb": 4096,
            "tier": "primary_worker",
            "capabilities": ["terminal"],
        },
        node_token=node_token,
    )
    return store, previous_store, admin_token, node_token


def test_default_and_extended_timeouts_decoupled_from_30s(tmp_path, monkeypatch):
    from pai_mcp import server as mcp_server

    store, prev, admin_token, _ = _setup_api(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {admin_token}"}
            resp = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "payload": {"argv": ["echo", "default-timeout"]},
                },
            )
            assert resp.status_code == 202
            assert resp.json()["timeout_seconds"] == 300

            resp_long = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "timeout_seconds": 900,
                    "payload": {"argv": ["echo", "long-build"], "timeout": 900},
                },
            )
            assert resp_long.status_code == 202
            assert resp_long.json()["timeout_seconds"] == 900

            # MCP payload validator allows up to 3600s, decoupled from 30s wait_seconds.
            mcp_server._validate_task_payload("exec", {"argv": ["make"], "timeout": 1800})
    finally:
        middleware.token_manager.store = prev


def test_live_log_streaming_and_cancellation_through_node_agent(tmp_path, monkeypatch):
    store, prev, admin_token, node_token = _setup_api(tmp_path, monkeypatch)
    try:
        script = tmp_path / "stream_work.py"
        script.write_text("import time\nprint('step-1', flush=True)\ntime.sleep(0.4)\nprint('step-2', flush=True)\ntime.sleep(10)\n")
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {admin_token}"}
            submitted = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "timeout_seconds": 60,
                    "payload": {
                        "argv": [sys.executable, str(script)],
                        "timeout": 60,
                    },
                },
            )
            assert submitted.status_code == 202
            assert submitted.json()["status"] == "queued"
            task_id = submitted.json()["task_id"]

            # Wire NodeAgent directly to FastAPI TestClient via ASGI/TestClient adapter
            class _AdapterTransport(httpx.BaseTransport):
                def handle_request(self, request: httpx.Request) -> httpx.Response:
                    resp = client.request(
                        request.method,
                        str(request.url.raw_path.decode("ascii")),
                        headers=dict(request.headers),
                        content=request.content,
                    )
                    return httpx.Response(resp.status_code, headers=resp.headers, content=resp.content)

            http = httpx.Client(base_url="http://testserver", transport=_AdapterTransport(), trust_env=False)
            agent = NodeAgent("pi5", "http://testserver", node_token, progress_interval=0.2, http_client=http)
            worker = threading.Thread(target=agent.run_once, daemon=True)
            worker.start()

            # Wait until first log chunk streams in while process is still running.
            deadline = time.monotonic() + 5.0
            logs_seen = []
            while time.monotonic() < deadline:
                logs_resp = client.get(f"/v1/tasks/{task_id}/logs", headers=headers)
                assert logs_resp.status_code == 200
                data = logs_resp.json()
                if data["chunks"]:
                    logs_seen = data["chunks"]
                    break
                time.sleep(0.1)
            assert logs_seen, "Expected live log chunks before process exit"

            # Cancel actively running task; worker must terminate subprocess group.
            cancel_resp = client.post(f"/v1/tasks/{task_id}/cancel", headers=headers)
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "cancelling"

            worker.join(timeout=8.0)
            assert not worker.is_alive()
            http.close()

            final_task = client.get(f"/v1/tasks/{task_id}", headers=headers).json()
            assert final_task["status"] == "cancelled"
            assert final_task["lifecycle_state"] == "CANCELLED"
            assert "step-1" in final_task["stdout_tail"]
    finally:
        middleware.token_manager.store = prev


def test_execution_deadline_sets_timed_out_status(tmp_path, monkeypatch):
    store, prev, admin_token, _ = _setup_api(tmp_path, monkeypatch)
    try:
        script = tmp_path / "timeout_work.py"
        script.write_text("import time\nprint('partial', flush=True)\ntime.sleep(5)\n")
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {admin_token}"}
            resp = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "timeout_seconds": 1,
                    "payload": {
                        "argv": [sys.executable, str(script)],
                        "timeout": 1,
                    },
                },
            )
            assert resp.json()["status"] == "queued"
            task_id = resp.json()["task_id"]
            claimed = store.claim_next_task("pi5")
            result = TaskRunner().execute(claimed)
            assert result["timed_out"] is True
            assert result["returncode"] == 124
            assert "partial" in result["stdout"]
            assert store.finish_task(task_id, result, result.get("error"))
            final = client.get(f"/v1/tasks/{task_id}", headers=headers).json()
            assert final["status"] == "timed_out"
            assert final["lifecycle_state"] == "TIMED_OUT"
            assert final["exit_code"] == 124
    finally:
        middleware.token_manager.store = prev


def test_idempotency_offline_queue_filtering_and_pruning(tmp_path, monkeypatch):
    store, prev, admin_token, _ = _setup_api(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {admin_token}"}
            first = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "idempotency_key": "deploy-build-1",
                    "idempotent": True,
                    "max_attempts": 3,
                    "payload": {"argv": ["hostname"]},
                },
            )
            assert first.status_code == 202
            second = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "idempotency_key": "deploy-build-1",
                    "payload": {"argv": ["hostname"]},
                },
            )
            assert second.status_code == 202
            assert second.json()["task_id"] == first.json()["task_id"]
            assert second.json()["deduplicated"] is True

            conflict = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "idempotency_key": "deploy-build-1",
                    "payload": {"argv": ["uptime"]},
                },
            )
            assert conflict.status_code == 409

            # Offline worker queueing transitions waiting_for_worker -> queued -> running on claim
            store.register_node(
                {"node_id": "offline-worker", "hostname": "off", "architecture": "x86_64", "ram_mb": 2048, "tier": "worker"},
                "off-secret",
            )
            with store.connect() as db:
                old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
                db.execute("UPDATE nodes SET last_seen=? WHERE node_id='offline-worker'", (old,))
            assert client.post(
                "/v1/tasks",
                headers=headers,
                json={"target_node": "offline-worker", "operation": "exec", "payload": {"argv": ["hostname"]}},
            ).status_code == 409
            queued_off = client.post(
                "/v1/tasks",
                headers=headers,
                json={
                    "target_node": "offline-worker",
                    "operation": "exec",
                    "allow_offline_queue": True,
                    "payload": {"argv": ["hostname"]},
                },
            )
            assert queued_off.status_code == 202
            assert queued_off.json()["status"] == "waiting_for_worker"
            assert queued_off.json()["lifecycle_state"] == "WAITING_FOR_WORKER"

            claimed_off = store.claim_next_task("offline-worker")
            assert claimed_off["task_id"] == queued_off.json()["task_id"]
            assert claimed_off["status"] == "running"

            # Filtering
            listed = client.get("/v1/tasks?target_node=offline-worker&status=running", headers=headers)
            assert listed.status_code == 200
            assert len(listed.json()["tasks"]) == 1

            # Retention pruning
            assert store.finish_task(claimed_off["task_id"], {"returncode": 0, "stdout": "ok"})
            old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
            with store.connect() as db:
                db.execute("UPDATE tasks SET completed_at=?, updated_at=? WHERE task_id=?", (old_ts, old_ts, claimed_off["task_id"]))
            pruned = store.prune_task_history(retention_days=30)
            assert pruned["tasks_deleted"] == 1
            assert store.get_task(claimed_off["task_id"]) is None

            # Nested payload.timeout_seconds honored when top-level timeout_seconds omitted
            nested = client.post(
                "/v1/tasks",
                headers=headers,
                json={"target_node": "pi5", "operation": "shell", "payload": {"command": "echo hi", "timeout_seconds": 120}},
            )
            assert nested.status_code == 202
            assert nested.json()["timeout_seconds"] == 120

            # Conflicting payload.timeout and payload.timeout_seconds rejected
            conflict = client.post(
                "/v1/tasks",
                headers=headers,
                json={"target_node": "pi5", "operation": "shell", "payload": {"command": "echo hi", "timeout": 60, "timeout_seconds": 120}},
            )
            assert conflict.status_code == 400

            # Scoped deployment visibility returns owner_maintenance without cross-client leakage
            deploy_token = store.issue_token("deploy-cli", "admin", "owner", {"deploy:execute"})
            dresp = client.post(
                "/v1/tasks",
                headers={"Authorization": f"Bearer {deploy_token}"},
                json={"target_node": "oracle", "operation": "owner_maintenance", "payload": {"action": "deploy_hermes_control_plane", "release": "a" * 40}},
            )
            assert dresp.status_code == 202
            dtid = dresp.json()["task_id"]
            # External client cannot read other client's raw task via /v1/tasks/{id}, but CAN inspect /v1/deployments
            ext_token = store.issue_token("ext-viewer", "external-brain", "owner", {"nodes:read", "terminal:execute"})
            h_ext = {"Authorization": f"Bearer {ext_token}"}
            assert client.get(f"/v1/tasks/{dtid}", headers=h_ext).status_code == 403
            deps = client.get("/v1/deployments", headers=h_ext)
            assert deps.status_code == 200
            match = next(d for d in deps.json()["deployments"] if d["task_id"] == dtid)
            assert match["action"] == "deploy_hermes_control_plane" and match["release"] == "a" * 40
            assert "client_id" not in match
    finally:
        middleware.token_manager.store = prev
