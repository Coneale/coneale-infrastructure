"""Tests for Phase 8 persistent context freshness and workflow scheduling."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.storage import get_store
from personal_ai_api.auth import middleware
from personal_ai_api.server.app import app


def test_context_freshness_and_idempotent_workflow_scheduling(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "sched.sqlite3"))
    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-sched", "admin", "owner", ADMIN_SCOPES)
    store.register_node(
        {"node_id": "pi5", "hostname": "pi5", "architecture": "aarch64", "ram_mb": 4096, "tier": "primary_worker"},
        "node-secret-s",
    )
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {admin_token}"}
            store.add_document("Coneale Runbook", "Operational procedures for Coneale", source="docs")
            query = client.post("/v1/context/query", headers=headers, json={"query": "Coneale Runbook"})
            assert query.status_code == 200
            item = query.json()["results"][0]
            assert item["freshness"] == "fresh"
            assert isinstance(item["age_seconds"], int)

            # Control plane target blocked
            assert (
                client.post(
                    "/v1/workflows/schedules",
                    headers=headers,
                    json={
                        "schedule_id": "bad-oracle",
                        "target_node": "oracle",
                        "operation": "exec",
                        "payload": {"argv": ["hostname"]},
                    },
                ).status_code
                == 403
            )

            created = client.post(
                "/v1/workflows/schedules",
                headers=headers,
                json={
                    "schedule_id": "pi-health",
                    "target_node": "pi5",
                    "operation": "exec",
                    "payload": {"argv": ["uptime"]},
                    "interval_seconds": 300,
                },
            )
            assert created.status_code == 201
            past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            with store.connect() as db:
                db.execute("UPDATE workflow_schedules SET next_run_at=? WHERE schedule_id='pi-health'", (past,))

            dispatched = store.dispatch_due_schedules()
            assert len(dispatched) == 1
            assert dispatched[0]["status"] == "queued"

            # Repeating dispatch in same window does not duplicate
            assert store.dispatch_due_schedules() == []

            cancelled = client.post("/v1/workflows/schedules/pi-health/cancel", headers=headers)
            assert cancelled.status_code == 200
            assert cancelled.json()["enabled"] is False
    finally:
        middleware.token_manager.store = prev
