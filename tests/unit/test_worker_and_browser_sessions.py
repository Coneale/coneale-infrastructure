"""Tests for Phase 3 worker selection/inventory and Phase 4 browser sessions."""

from __future__ import annotations

from fastapi.testclient import TestClient

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.execution_placement import select_worker
from control_plane.storage import get_store
from node_agent.core.agent import NodeAgent
from personal_ai_api.auth import middleware
from personal_ai_api.server.app import app


def test_capability_based_worker_selection():
    nodes = [
        {"node_id": "oracle", "tier": "control_plane", "status": "online", "capabilities": ["terminal"]},
        {"node_id": "instabox", "tier": "worker", "status": "offline", "capabilities": ["terminal", "graphical"]},
        {
            "node_id": "pi5",
            "tier": "primary_worker",
            "status": "online",
            "capabilities": ["terminal", "graphical", "wayland"],
            "metadata": {"memory_available_kb": 2000000, "browser_available": True, "desktop_available": True},
        },
        {
            "node_id": "gcp-worker",
            "tier": "worker",
            "status": "online",
            "capabilities": ["terminal"],
            "metadata": {"memory_available_kb": 4000000, "browser_available": False},
        },
    ]
    assert select_worker(nodes, required_capabilities=["graphical", "browser"])["node_id"] == "pi5"
    assert select_worker(nodes, required_capabilities=["terminal"])["node_id"] == "gcp-worker"
    assert select_worker(nodes, preferred_node="instabox") is None


def test_node_agent_reports_storage_and_environment_capabilities():
    agent = NodeAgent("pi5-test", "http://127.0.0.1:8000")
    status = agent.get_node_status()
    assert status["storage_total_mb"] > 0
    assert isinstance(status["installed_tools"], dict)
    assert isinstance(status["mounts"], list)


def test_browser_session_registration_and_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "browser.sqlite3"))
    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-b", "admin", "owner", ADMIN_SCOPES)
    ext_token = store.issue_token("ext-b", "external-brain", "owner", {"nodes:read"})
    try:
        with TestClient(app) as client:
            h_admin = {"Authorization": f"Bearer {admin_token}"}
            h_ext = {"Authorization": f"Bearer {ext_token}"}

            assert (
                client.post(
                    "/v1/browser/sessions",
                    headers=h_ext,
                    json={"node_id": "pi5", "browser": "chrome"},
                ).status_code
                == 403
            )

            created = client.post(
                "/v1/browser/sessions",
                headers=h_admin,
                json={
                    "node_id": "pi5",
                    "browser": "chrome",
                    "profile_label": "owner-default",
                    "permissions": ["page:inspect", "tab:screenshot"],
                    "authorized_tabs": [{"title": "Cloudflare", "url": "https://dash.cloudflare.com"}],
                    "ttl_seconds": 900,
                },
            )
            assert created.status_code == 201
            sid = created.json()["session_id"]
            assert created.json()["status"] == "active"

            listed = client.get("/v1/browser/sessions", headers=h_admin)
            assert listed.status_code == 200
            assert len(listed.json()["sessions"]) == 1

            revoked = client.post(f"/v1/browser/sessions/{sid}/revoke", headers=h_admin)
            assert revoked.status_code == 200
            assert revoked.json()["status"] == "revoked"
            assert client.get("/v1/browser/sessions", headers=h_admin).json()["count"] == 0
    finally:
        middleware.token_manager.store = prev


def test_node_agent_merges_execution_helper_wayland_and_cli_capabilities(monkeypatch):
    from node_agent.core.agent import NodeAgent

    agent = NodeAgent("pi5", "http://127.0.0.1:8000", "tok")
    monkeypatch.setattr(
        agent,
        "_probe_helper_capabilities",
        lambda: {
            "wayland": True,
            "study": True,
            "browser": "/usr/bin/google-chrome",
            "tools": {"wrangler": True, "render": True, "gh": True},
            "cli_capabilities": [
                {"cli": "wrangler", "provider": "cloudflare", "status": "unauthenticated", "installation_scope": "execution_helper", "path": "/home/bchbenjamin/.local/bin/wrangler", "version": "4.171.0"},
            ],
            "ssd_present": False,
            "cf_token_file": True,
        },
    )
    assert "study" in agent._detect_environment_capabilities()["capabilities"]
    status = agent.get_node_status()
    assert status["desktop_available"] is True
    assert status["desktop_session"] in ("wayland", "x11")
    assert status["installed_tools"]["wrangler"] is True
    assert status["installed_tools"]["render"] is True
    assert status["cloudflare_token_configured"] is True
    assert status["cli_capabilities"][0]["installation_scope"] == "execution_helper"


def test_intelligent_placement_and_pi_offline_acceptance_matrix(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from control_plane.execution_placement import explain_worker_placement

    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "matrix.sqlite3"))
    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-matrix", "admin", "owner", ADMIN_SCOPES)

    store.register_node(
        {
            "node_id": "pi5",
            "hostname": "raspberrypi",
            "architecture": "aarch64",
            "ram_mb": 4096,
            "tier": "primary_worker",
            "capabilities": ["terminal", "graphical", "wayland", "browser", "study"],
            "metadata": {
                "memory_available_kb": 2_000_000,
                "storage_available_mb": 10_000,
                "browser_available": True,
                "desktop_available": True,
                "installed_tools": {"gh": True, "render": True, "wrangler": True},
                "cli_capabilities": [
                    {"cli": "gh", "status": "operational"},
                    {"cli": "render", "status": "operational"},
                    {"cli": "wrangler", "status": "runtime_incompatible"},
                ],
            },
        },
        "tok-pi5",
    )
    store.register_node(
        {
            "node_id": "instabox",
            "hostname": "coneale-instabox",
            "architecture": "x86_64",
            "ram_mb": 8192,
            "tier": "worker",
            "capabilities": ["terminal", "graphical", "browser", "study"],
            "metadata": {
                "memory_available_kb": 6_000_000,
                "storage_available_mb": 30_000,
                "browser_available": True,
                "desktop_available": True,
                "installed_tools": {"gh": True, "wrangler": True},
                "cli_capabilities": [
                    {"cli": "gh", "status": "operational"},
                    {"cli": "wrangler", "status": "operational"},
                ],
            },
        },
        "tok-insta",
    )

    try:
        with TestClient(app) as client:
            h = {"Authorization": f"Bearer {admin_token}"}

            # Scenario 1: Both online -> unpinned 'auto' chooses compatible worker, wrangler picks instabox.
            pv_wrangler = client.get("/v1/nodes/placement-preview?target_node=auto&required_tools=wrangler", headers=h).json()
            assert pv_wrangler["selected_node"] == "instabox"
            assert any(r["node_id"] == "pi5" and "runtime_incompatible" in str(r["reasons"]) for r in pv_wrangler["rejected_workers"])

            automatic_session = client.post(
                "/v1/browser/sessions",
                headers=h,
                json={"node_id": "auto", "browser": "chrome", "profile_label": "unpaired"},
            )
            assert automatic_session.status_code == 201
            assert automatic_session.json()["node_id"] == "instabox"

            # Scenario 2: Pi offline, InstaBox online -> portable & study workloads move to instabox, pinned pi5 refuses silent fallback!
            stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            with store.connect() as db:
                db.execute("UPDATE nodes SET last_seen=? WHERE node_id='pi5'", (stale,))

            portable = client.post(
                "/v1/tasks",
                headers=h,
                json={"target_node": "auto", "operation": "exec", "payload": {"argv": ["hostname"]}, "required_capabilities": ["terminal"]},
            )
            assert portable.status_code == 202
            assert portable.json()["target_node"] == "instabox"

            pinned_pi = client.post(
                "/v1/tasks",
                headers=h,
                json={"target_node": "pi5", "operation": "exec", "payload": {"argv": ["hostname"]}},
            )
            assert pinned_pi.status_code == 409

            browser_auto = client.post(
                "/v1/browser/sessions",
                headers=h,
                json={"node_id": "auto", "browser": "chrome", "profile_label": "portable"},
            )
            assert browser_auto.status_code == 201
            assert browser_auto.json()["node_id"] == "instabox"

            # Central capabilities & diagnostics remain healthy when Pi is offline.
            diag = client.get("/v1/diagnostics", headers=h)
            assert diag.status_code == 200
            assert any(f["category"] == "worker_offline" and f["component"] == "pi5" for f in diag.json()["findings"])

            audit_resp = client.get("/v1/audit?limit=10", headers=h)
            assert audit_resp.status_code == 200 and audit_resp.json()["count"] >= 1

            # Scenario 3: Both offline -> clear placement explanation without crashing or falling back to Oracle.
            with store.connect() as db:
                db.execute("UPDATE nodes SET last_seen=? WHERE node_id='instabox'", (stale,))

            both_off = client.post(
                "/v1/tasks",
                headers=h,
                json={"target_node": "auto", "operation": "exec", "payload": {"argv": ["hostname"]}},
            )
            assert both_off.status_code == 409
            assert both_off.json()["detail"]["reason_code"] == "worker_offline"

            # Oracle always rejected by explain_worker_placement.
            oracle_blocked = explain_worker_placement(store.list_nodes(), target_node="oracle")
            assert oracle_blocked["reason_code"] == "control_plane_forbidden"
            assert oracle_blocked["selected_node"] is None
    finally:
        middleware.token_manager.store = prev
