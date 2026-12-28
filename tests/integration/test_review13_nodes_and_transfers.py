import json
import subprocess
import pytest
from fastapi.testclient import TestClient
from control_plane.storage import get_store
from control_plane import ssh_nodes
from personal_ai_api.auth.middleware import get_current_client
from personal_ai_api.server.app import app


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "state.sqlite"))
    store = get_store()
    identity = {
        "client_id": "owner-a",
        "user": "owner",
        "client_type": "owner",
        "scopes": {"nodes:read", "nodes:admin", "files:read", "files:write"},
    }
    app.dependency_overrides[get_current_client] = lambda: identity
    yield TestClient(app), store, identity
    app.dependency_overrides.clear()


def test_distinct_revoke_remove_confirmation_and_protection(api):
    c, store, identity = api
    for nid, extra in [
        ("pi5", {}),
        ("any-name", {"metadata": {"essential": True}}),
        ("controller", {"tier": "control_plane"}),
        ("test", {}),
    ]:
        store.register_node({"node_id": nid, **extra}, "fixture")
    for nid in ["pi5", "any-name", "controller"]:
        assert c.post(f"/v1/nodes/{nid}/revoke").status_code == 403
        assert (
            c.post(f"/v1/nodes/{nid}/remove", json={"confirm_node_id": nid}).status_code
            == 403
        )
        assert store.verify_node_token(nid, "fixture")
    assert (
        c.post("/v1/nodes/test/remove", json={"confirm_node_id": "wrong"}).status_code
        == 400
    )
    assert c.post("/v1/nodes/test/revoke").json()["status"] == "revoked"
    assert store.get_node("test") and not store.verify_node_token("test", "fixture")
    assert (
        c.post("/v1/nodes/test/remove", json={"confirm_node_id": "test"}).json()[
            "status"
        ]
        == "removed"
    )
    assert store.get_node("test") is None
    with store.connect() as db:
        assert {r[0] for r in db.execute("SELECT operation FROM audit_events")} >= {
            "nodes:remove",
            "nodes:revoke",
        }
    identity["scopes"] = {"nodes:read"}
    assert c.post("/v1/nodes/test/revoke").status_code == 403


def test_removal_refuses_running_jobs_and_preserves_history(api):
    c, store, _ = api
    store.register_node({"node_id": "test"}, "fixture")
    with store.connect() as db:
        db.execute(
            "INSERT INTO tasks(task_id,target_node,operation,payload_json,required_scope,client_id,user_identity,status,requires_approval,created_at,updated_at) VALUES('t','test','exec','{}','terminal:execute','owner-a','owner','running',0,'now','now')"
        )
    assert (
        c.post("/v1/nodes/test/remove", json={"confirm_node_id": "test"}).status_code
        == 409
    )
    with store.connect() as db:
        db.execute("UPDATE tasks SET status='completed' WHERE task_id='t'")
    assert (
        c.post("/v1/nodes/test/remove", json={"confirm_node_id": "test"}).status_code
        == 200
    )
    assert store.get_task("t")["status"] == "completed"


def test_ssh_registration_not_a_worker_or_privilege_bypass(api, monkeypatch):
    c, store, identity = api
    config = {
        "device": {
            "host": "192.0.2.5",
            "remote_user": "tester",
            "allow_privileged": False,
        }
    }
    monkeypatch.setattr(ssh_nodes, "load_target_registry", lambda: config)
    assert c.get("/v1/ssh-nodes/candidates").json()["devices"][0]["target"] == "device"
    body = {
        "label": "CPU box",
        "allowed_client_ids": ["owner-a"],
        "enabled": True,
        "policy": "read_only",
    }
    assert (
        c.put(
            "/v1/ssh-nodes/device", json={**body, "identity_file": "/tmp/key"}
        ).status_code
        == 422
    )
    assert (
        c.put("/v1/ssh-nodes/device", json={**body, "policy": "admin"}).status_code
        == 400
    )
    assert c.put("/v1/ssh-nodes/device", json=body).json()["execution_allowed"] is False
    assert store.list_nodes() == []
    assert c.get("/v1/nodes").json()["online_execution_nodes"] == []
    with pytest.raises(PermissionError):
        ssh_nodes.enforce(
            store, "device", "other", {"argv": ["uname"], "privileged": False}
        )
    with pytest.raises(PermissionError):
        ssh_nodes.enforce(
            store, "device", "owner-a", {"argv": ["rm", "x"], "privileged": False}
        )
    ssh_nodes.enforce(
        store, "device", "owner-a", {"argv": ["uname", "-m"], "privileged": False}
    )
    monkeypatch.setattr(ssh_nodes, "build_ssh_argv", lambda *_: ["fixture"])
    monkeypatch.setattr(
        ssh_nodes.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stderr=b""),
    )
    assert c.post("/v1/ssh-nodes/device/validate").json()["health"] == "ready"
    assert (
        c.put("/v1/ssh-nodes/device", json={**body, "enabled": False}).status_code
        == 200
    )
    with pytest.raises(PermissionError):
        ssh_nodes.enforce(
            store, "device", "owner-a", {"argv": ["uname"], "privileged": False}
        )
    assert (
        c.post(
            "/v1/ssh-nodes/device/remove", json={"confirm_target": "other"}
        ).status_code
        == 400
    )
    assert c.post(
        "/v1/ssh-nodes/device/remove", json={"confirm_target": "device"}
    ).json()["device_unchanged"]


def test_transfer_tasks_have_server_bound_identity_and_no_shell_permission(api):
    c, store, identity = api
    store.register_node({"node_id": "worker"}, "fixture")
    payload = {
        "action": "begin",
        "direction": "upload",
        "root": "workspace",
        "path": "binary",
        "size": 0,
        "sha256": "0" * 64,
    }
    res = c.post(
        "/v1/tasks",
        json={
            "target_node": "worker",
            "operation": "file_transfer",
            "payload": payload,
        },
    )
    assert res.status_code == 202, res.text
    task = store.get_task(res.json()["task_id"])
    assert task["payload"]["principal"] == json.dumps(
        ["owner-a", "owner", "worker"], separators=(",", ":")
    )
    assert set(task["payload"]["scopes"]) == {"files:read", "files:write"}
    assert not task["requires_approval"]
    bad = c.post(
        "/v1/tasks",
        json={
            "target_node": "worker",
            "operation": "file_transfer",
            "payload": {**payload, "principal": "other"},
        },
    )
    assert bad.status_code == 400
    identity["scopes"] = {"files:read"}
    assert (
        c.post(
            "/v1/tasks",
            json={
                "target_node": "worker",
                "operation": "file_transfer",
                "payload": payload,
            },
        ).status_code
        == 403
    )


def test_authenticated_http_transfer_through_real_worker_subprocess(
    tmp_path, monkeypatch
):
    """Isolated HTTP transport + real fixed controller execution, not a mocked file backend."""
    import base64
    import hashlib
    import shutil
    from pathlib import Path
    from personal_ai_api.auth import middleware
    from node_agent.execution.runner import TaskRunner

    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "e2e.sqlite"))
    monkeypatch.setenv("HOME", str(tmp_path / "owner"))
    monkeypatch.delenv("PAI_EXECUTION_HELPER", raising=False)
    monkeypatch.delenv("PAI_NODE_AGENT_REQUIRE_USER_HELPER", raising=False)
    home = tmp_path / "owner"
    (home / "hermes-workspace").mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    shutil.copyfile(
        Path(__file__).resolve().parents[2] / "integrations/files/transfers.py",
        home / ".local/bin/coneale-transfer",
    )
    store = get_store()
    monkeypatch.setattr(middleware.token_manager, "store", store)
    token = store.issue_token(
        "file-client", "mcp", "owner", {"files:read", "files:write"}
    )
    headers = {"Authorization": "Bearer " + token}
    store.register_node({"node_id": "fixture-worker"}, "node-fixture")
    worker_headers = {"Authorization": "Bearer node-fixture"}
    client = TestClient(app)
    runner = TaskRunner()

    def transfer(request):
        response = client.post(
            "/v1/tasks",
            headers=headers,
            json={
                "target_node": "fixture-worker",
                "operation": "file_transfer",
                "payload": request,
            },
        )
        assert response.status_code == 202, response.text
        task_id = response.json()["task_id"]
        claimed = client.post(
            "/v1/nodes/fixture-worker/tasks/next", headers=worker_headers
        ).json()["task"]
        assert claimed["task_id"] == task_id
        result = runner.execute(claimed)
        assert result["returncode"] == 0, result
        assert (
            client.post(
                f"/v1/nodes/fixture-worker/tasks/{task_id}/result",
                headers=worker_headers,
                json={"result": result},
            ).status_code
            == 200
        )
        retrieved = client.get("/v1/tasks/" + task_id, headers=headers)
        assert retrieved.status_code == 200
        return json.loads(retrieved.json()["result"]["stdout"])

    data = bytes(range(256)) * 40
    digest = hashlib.sha256(data).hexdigest()
    begin = transfer(
        {
            "action": "begin",
            "direction": "upload",
            "root": "workspace",
            "path": "fixture.bin",
            "size": len(data),
            "sha256": digest,
        }
    )
    tid = begin["transfer_id"]
    for offset in range(0, len(data), 4096):
        chunk = data[offset : offset + 4096]
        transfer(
            {
                "action": "chunk",
                "transfer_id": tid,
                "offset": offset,
                "data": base64.b64encode(chunk).decode(),
                "sha256": hashlib.sha256(chunk).hexdigest(),
            }
        )
    assert transfer({"action": "finish", "transfer_id": tid})["sha256"] == digest
    assert (home / "hermes-workspace/fixture.bin").read_bytes() == data
    begin = transfer(
        {
            "action": "begin",
            "direction": "download",
            "root": "workspace",
            "path": "fixture.bin",
        }
    )
    received = bytearray()
    for offset in range(0, len(data), 4096):
        page = transfer(
            {"action": "read", "transfer_id": begin["transfer_id"], "offset": offset}
        )
        received.extend(base64.b64decode(page["data"]))
    assert hashlib.sha256(received).hexdigest() == digest
    assert (
        transfer({"action": "finish", "transfer_id": begin["transfer_id"]})["status"]
        == "complete"
    )


def test_transfer_begin_direction_and_requested_scope_enforced_before_queue(api):
    c, store, identity = api
    store.register_node({"node_id": "worker"}, "fixture")
    identity["scopes"] = {"files:write"}
    upload = {
        "action": "begin",
        "direction": "upload",
        "root": "workspace",
        "path": "new",
        "size": 0,
        "sha256": "0" * 64,
    }
    body = {
        "target_node": "worker",
        "operation": "file_transfer",
        "payload": upload,
        "required_scope": "files:write",
    }
    assert c.post("/v1/tasks", json=body).status_code == 202
    download = {
        "action": "begin",
        "direction": "download",
        "root": "workspace",
        "path": "existing",
    }
    assert (
        c.post(
            "/v1/tasks",
            json={**body, "payload": download, "required_scope": "files:read"},
        ).status_code
        == 403
    )
    assert (
        c.post("/v1/tasks", json={**body, "required_scope": "files:read"}).status_code
        == 400
    )
