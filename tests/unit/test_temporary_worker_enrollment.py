"""Tests for short-lived temporary laptop enrollment, expiry, revocation, and cleanup."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from control_plane.storage import SQLiteStore


def _load_temp_enroll_module():
    path = Path(__file__).resolve().parents[2] / "deployment/install/enroll-temporary-worker.py"
    spec = importlib.util.spec_from_file_location("enroll_temporary_worker", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_temporary_enrollment_lifecycle_expiry_and_revocation(tmp_path, monkeypatch):
    import personal_ai_api.auth.middleware as middleware
    from personal_ai_api.server.app import app

    db_path = tmp_path / "temp_nodes.sqlite3"
    monkeypatch.setenv("PAI_DB_PATH", str(db_path))
    store = SQLiteStore(str(db_path))
    monkeypatch.setattr("control_plane.storage._store", store)
    monkeypatch.setattr("control_plane.storage._store_path", str(db_path))
    monkeypatch.setattr(middleware, "token_manager", store)

    admin_tok = store.issue_token("admin-cli", "admin", "owner", {"nodes:admin", "nodes:read"})
    ext_tok = store.issue_token("ext-cli", "external-brain", "owner", {"nodes:read"})

    with TestClient(app) as client:
        # External-brain cannot temporary-enroll a node
        denied = client.post(
            "/v1/nodes/temporary-enroll",
            headers={"Authorization": f"Bearer {ext_tok}"},
            json={"node_id": "fedora-temp", "ttl_seconds": 600, "allowed_modes": ["BROWSER_ONLY"]},
        )
        assert denied.status_code == 403

        # Control-plane IDs are rejected
        cp_denied = client.post(
            "/v1/nodes/temporary-enroll",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"node_id": "oracle", "ttl_seconds": 600},
        )
        assert cp_denied.status_code == 403

        # Enroll temporary laptop with explicit modes and short TTL
        enrolled = client.post(
            "/v1/nodes/temporary-enroll",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "node_id": "fedora-kde-temp",
                "hostname": "fedora-laptop",
                "architecture": "x86_64",
                "capabilities": ["terminal", "browser"],
                "ttl_seconds": 600,
                "allowed_modes": ["AUTOMATIC", "BROWSER_ONLY"],
            },
        )
        assert enrolled.status_code == 200
        body = enrolled.json()
        assert body["ephemeral"] is True
        assert body["expires_at"]
        assert body["allowed_modes"] == ["AUTOMATIC", "BROWSER_ONLY"]
        node_tok = body["node_token"]

        # Heartbeat succeeds while valid
        hb = client.post(
            "/v1/nodes/fedora-kde-temp/heartbeat",
            headers={"Authorization": f"Bearer {node_tok}"},
            json={"temporary": True, "browser_available": True},
        )
        assert hb.status_code == 200

        # Expire the temporary node and verify auth + heartbeat fail closed
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with store.connect() as db:
            db.execute("UPDATE nodes SET expires_at=? WHERE node_id='fedora-kde-temp'", (past,))
        assert not store.verify_node_token("fedora-kde-temp", node_tok)
        hb_expired = client.post(
            "/v1/nodes/fedora-kde-temp/heartbeat",
            headers={"Authorization": f"Bearer {node_tok}"},
            json={"temporary": True},
        )
        assert hb_expired.status_code == 401
        node_info = client.get("/v1/nodes/fedora-kde-temp", headers={"Authorization": f"Bearer {admin_tok}"}).json()
        assert node_info["status"] == "offline"
        assert node_info["expired"] is True

        # Re-enroll and test explicit revocation
        enrolled2 = client.post(
            "/v1/nodes/temporary-enroll",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={"node_id": "win11-temp", "ttl_seconds": 600, "allowed_modes": ["FULL_DESKTOP"]},
        ).json()
        assert client.delete("/v1/nodes/win11-temp", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200
        assert not store.verify_node_token("win11-temp", enrolled2["node_token"])


def test_temporary_foreground_runner_cleans_up_without_persistent_services(monkeypatch, tmp_path):
    mod = _load_temp_enroll_module()
    reg = mod.build_temporary_registration("win11-temp", ttl_seconds=600, allowed_modes=["BROWSER_ONLY"])
    assert reg["ephemeral"] is True
    assert reg["allowed_modes"] == ["BROWSER_ONLY"]
    with pytest.raises(ValueError):
        mod.build_temporary_registration("win11-temp", ttl_seconds=30)

    seen_dirs = []
    orig_mkdtemp = mod.tempfile.mkdtemp

    def track_mkdtemp(**kwargs):
        d = orig_mkdtemp(dir=str(tmp_path), **{k: v for k, v in kwargs.items() if k != "dir"})
        seen_dirs.append(Path(d))
        return d

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            class Resp:
                status_code = 200

                def raise_for_status(self):
                    return None

            assert json["temporary"] is True
            assert seen_dirs[0].exists()
            return Resp()

    monkeypatch.setattr(mod.tempfile, "mkdtemp", track_mkdtemp)
    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    rc = mod.run_foreground_worker(
        "https://controller.example",
        "win11-temp",
        "pai_node_" + "x" * 44,
        ttl_seconds=600,
        allowed_modes=["BROWSER_ONLY"],
        heartbeat_interval=0.01,
        max_cycles=1,
    )
    assert rc == 0
    assert seen_dirs and not seen_dirs[0].exists()
