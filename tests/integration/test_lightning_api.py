from fastapi.testclient import TestClient


def test_live_http_contract_is_scoped_and_billing_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "api.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN", "fixture-admin")
    monkeypatch.setenv("PAI_SCHEDULER_INTERVAL_SECONDS", "0")
    policy = tmp_path / "lightning.json"
    policy.write_text('{"enabled":false,"auto_wake":false}')
    policy.chmod(0o640)
    monkeypatch.setenv("CONEALE_LIGHTNING_POLICY", str(policy))
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app

    store = get_store()
    monkeypatch.setattr(middleware.token_manager, "store", store)
    auth = {"Authorization": "Bearer fixture-admin"}
    with TestClient(app) as c:
        assert c.get("/v1/nodes/lightning-01/lifecycle").status_code == 401
        inventory = c.get("/v1/nodes", headers=auth).json()
        assert any(n["node_id"] == "lightning-01" for n in inventory["nodes"])
        state = c.get("/v1/nodes/lightning-01/lifecycle", headers=auth).json()
        assert state["billing_policy"] == "free_only" and state["auto_wake"] is False
        r = c.post(
            "/v1/tasks",
            headers=auth,
            json={
                "target_node": "lightning-01",
                "operation": "exec",
                "payload": {"argv": ["python3", "-c", "print(1)"]},
            },
        )
        assert (
            r.status_code == 409
            and r.json()["detail"]["reason_code"] == "lightning_management_disabled"
        )
        r = c.post(
            "/v1/tasks",
            headers=auth,
            json={
                "target_node": "lightning-01",
                "operation": "node_lifecycle",
                "payload": {"action": "stop"},
                "allow_offline_queue": True,
            },
        )
        assert r.status_code == 202 and r.json()["status"] == "approval_required"
        assert not r.json()["approved"]


def test_mcp_uses_existing_submit_and_rejects_arbitrary_lifecycle_fields(monkeypatch):
    import pytest
    from pai_mcp import server

    with pytest.raises(ValueError):
        server._validate_task_payload(
            "node_lifecycle",
            {"action": "start", "machine": "gpu"},
            node_id="lightning-01",
        )
    with pytest.raises(ValueError):
        server._validate_task_payload(
            "node_lifecycle", {"action": "stop"}, node_id="pi5"
        )
    server._validate_task_payload(
        "node_lifecycle", {"action": "stop"}, node_id="lightning-01"
    )


def test_mcp_preserves_only_allowlisted_lifecycle_errors(monkeypatch):
    import httpx,pytest
    from pai_mcp import server
    monkeypatch.setattr(server,'_token',lambda:'fixture')
    class Client:
        def request(self,*args,**kwargs):return httpx.Response(409,json={'detail':{'reason_code':'free_eligibility_unknown','message':'private-upstream-secret'}})
    monkeypatch.setattr(server,'_sync_api_client',lambda:Client())
    with pytest.raises(RuntimeError) as e:server._api('POST','/v1/tasks',{})
    assert 'free_eligibility_unknown' in str(e.value)
    assert 'private-upstream-secret' not in str(e.value)
