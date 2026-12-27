"""End-to-end local API lifecycle test; no Pi or external services required."""

from fastapi.testclient import TestClient


def test_api_node_task_approval_and_context_lifecycle(tmp_path, monkeypatch):
    db_path = str(tmp_path / "api.sqlite3")
    monkeypatch.setenv("PAI_DB_PATH", db_path)
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN", "test-admin-token")
    monkeypatch.setenv("PAI_NODE_ENROLLMENT_TOKEN", "test-enrollment-token")

    import personal_ai_api.auth.middleware as middleware
    from control_plane.storage import get_store

    previous_store = middleware.token_manager.store
    store = get_store()
    middleware.token_manager.store = store

    from personal_ai_api.server.app import app

    try:
        with TestClient(app) as client:
            admin = {"Authorization": "Bearer test-admin-token"}
            assert client.get("/health").status_code == 200
            assert client.get("/v1/nodes").status_code == 401

            registration = client.post(
                "/v1/nodes/register",
                headers={"X-Node-Enrollment-Token": "test-enrollment-token"},
                json={
                    "node_id": "pi5",
                    "hostname": "raspberrypi",
                    "architecture": "aarch64",
                    "ram_mb": 4096,
                    "tier": "primary_worker",
                    "capabilities": ["terminal"],
                },
            )
            assert registration.status_code == 200
            node_token = registration.json()["node_token"]
            assert (
                client.get("/v1/nodes", headers=admin).json()["nodes"][0]["node_id"]
                == "pi5"
            )

            secret_payload = client.post(
                "/v1/tasks",
                headers=admin,
                json={
                    "target_node": "pi5",
                    "operation": "shell",
                    "payload": {
                        "command": "deploy",
                        "configuration": {"nested": [{"api_token": "synthetic-secret"}]},
                    },
                },
            )
            assert secret_payload.status_code == 400
            assert client.get("/v1/tasks/pending-approval", headers=admin).json()["tasks"] == []

            submitted = client.post(
                "/v1/tasks",
                headers=admin,
                json={
                    "target_node": "pi5",
                    "operation": "shell",
                    "payload": {"command": "echo approved"},
                },
            )
            assert submitted.status_code == 202
            task_id = submitted.json()["task_id"]
            assert submitted.json()["status"] == "approval_required"
            pending = client.get("/v1/tasks/pending-approval", headers=admin)
            assert (
                pending.status_code == 200
                and pending.json()["tasks"][0]["task_id"] == task_id
            )

            assert client.post(f"/v1/tasks/{task_id}/approve", headers=admin).status_code == 403
            approval_token = store.issue_token(
                "owner-approval-bridge-fixture", "admin", "owner", {"tasks:approve"}
            )
            approved = client.post(
                f"/v1/tasks/{task_id}/approve",
                headers={"Authorization": f"Bearer {approval_token}"},
            )
            assert approved.status_code == 200 and approved.json()["status"] == "queued"

            node_headers = {"Authorization": f"Bearer {node_token}"}
            assert (
                client.post(
                    "/v1/nodes/pi5/heartbeat",
                    headers=node_headers,
                    json={"cpu_count": 4},
                ).status_code
                == 200
            )
            claimed = client.post(
                "/v1/nodes/pi5/tasks/next", headers=node_headers
            ).json()["task"]
            assert claimed["task_id"] == task_id and claimed["approved"] is True
            reported = client.post(
                f"/v1/nodes/pi5/tasks/{task_id}/result",
                headers=node_headers,
                json={"result": {"stdout": "approved", "returncode": 0}},
            )
            assert reported.status_code == 200
            assert reported.json()["task"]["status"] == "completed"

            from control_plane import worker_admin
            admin_payload={"target_node":"pi5","operation":"admin_exec","payload":{"argv":["/usr/bin/id","-u"],"timeout":10}}
            assert client.post("/v1/tasks",headers=admin,json=admin_payload).status_code==409
            monkeypatch.setattr(worker_admin,"signer_ready",lambda:True)
            client.post("/v1/nodes/pi5/heartbeat",headers=node_headers,json={"worker_admin_ready":True})
            root_task=client.post("/v1/tasks",headers=admin,json=admin_payload)
            assert root_task.status_code==202,root_task.text
            root_id=root_task.json()["task_id"]
            assert root_task.json()["status"]=="approval_required"
            assert client.post("/v1/nodes/pi5/tasks/next",headers=node_headers).json()["task"] is None
            assert client.post(f"/v1/tasks/{root_id}/approve",headers=admin).status_code==403
            owner_headers={"Authorization":f"Bearer {approval_token}"}
            assert client.post(f"/v1/tasks/{root_id}/approve",headers=owner_headers).status_code==200
            monkeypatch.setattr(worker_admin,"signed_ticket",lambda task:"fixture-signed-ticket")
            root_claim=client.post("/v1/nodes/pi5/tasks/next",headers=node_headers).json()["task"]
            assert root_claim["task_id"]==root_id and root_claim["worker_admin_ticket"]=="fixture-signed-ticket"
            assert "worker_admin_ticket" not in client.get(f"/v1/tasks/{root_id}",headers=admin).json()
            assert client.post(f"/v1/nodes/pi5/tasks/{root_id}/result",headers=node_headers,json={"result":{"returncode":0}}).status_code==200

            indexer = store.issue_token(
                "context-indexer", "indexer", "owner", {"context:write"}
            )
            indexed = client.post(
                "/v1/context/index",
                headers={"Authorization": f"Bearer {indexer}"},
                json={
                    "title": "Pi runbook",
                    "body": "The Raspberry Pi 5 hosts Hermes and Beeper.",
                    "source": "runbook.md",
                },
            )
            assert indexed.status_code == 200
            context = client.post(
                "/v1/context/query", headers=admin, json={"query": "Raspberry Pi"}
            )
            assert context.status_code == 200 and context.json()["results"]
            assert (
                client.post(
                    "/v1/context/query",
                    headers={"Authorization": f"Bearer {indexer}"},
                    json={"query": "Pi"},
                ).status_code
                == 403
            )

            stale = client.post(
                "/v1/tasks",
                headers=admin,
                json={
                    "target_node": "pi5",
                    "operation": "shell",
                    "payload": {"command": "echo must-not-run"},
                },
            ).json()
            assert stale["status"] == "approval_required"
            cancelled = client.post(
                f"/v1/tasks/{stale['task_id']}/cancel",
                headers={"Authorization": f"Bearer {approval_token}"},
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "cancelled"
            assert store.claim_next_task("pi5") is None

            claimed = client.post(
                "/v1/tasks",
                headers=admin,
                json={
                    "target_node": "pi5",
                    "operation": "exec",
                    "payload": {"argv": ["hostname"]},
                },
            ).json()
            assert claimed["status"] == "queued"
            assert store.claim_next_task("pi5")["task_id"] == claimed["task_id"]
            cancelling = client.post(
                f"/v1/tasks/{claimed['task_id']}/cancel", headers=admin
            )
            assert cancelling.status_code == 200
            assert cancelling.json()["status"] == "cancelling"
            assert store.finish_task(claimed["task_id"], {"returncode": -15, "cancelled": True})
            assert (
                client.post(
                    f"/v1/tasks/{claimed['task_id']}/cancel", headers=admin
                ).status_code
                == 409
            )
            assert store.verify_audit_chain()

            limited = store.issue_token("read-only", "mcp", "owner", {"context:read"})
            assert (
                client.get(
                    "/v1/nodes", headers={"Authorization": f"Bearer {limited}"}
                ).status_code
                == 403
            )
            revoked = client.delete("/v1/nodes/pi5", headers=admin)
            assert revoked.status_code == 200
            assert (
                client.post(
                    "/v1/nodes/pi5/heartbeat", headers=node_headers, json={}
                ).status_code
                == 401
            )
    finally:
        middleware.token_manager.store = previous_store
