import pytest
from fastapi.testclient import TestClient
from control_plane.execution_placement import is_control_plane_node, placement_info, PLACEMENT_POLICY

@pytest.mark.parametrize("node",[
    {"node_id":"ORACLE"},
    {"node_id":"oci-hermes"},
    {"node_id":"worker1","hostname":"hermes-network-vnic"},
    {"node_id":"worker2","tailscale_ip":"100.124.153.66"},
    {"node_id":"worker3","tier":"primary_control_plane"},
])
def test_reserved_control_plane(node):
    assert is_control_plane_node(node)
    assert not placement_info(node)["execution_allowed"]

def test_worker_eligible():
    assert placement_info({"node_id":"pi5","hostname":"raspberrypi","tier":"primary_worker"}) == {"execution_allowed":True,"execution_role":"worker"}

def test_capability_guidance_uses_live_node_inventory_not_a_static_offline_claim():
    policy = PLACEMENT_POLICY["offline_behavior"]
    assert "list_nodes" in policy and "requested node is offline" in policy
    assert "No execution nodes are online" not in policy

def test_external_capability_guidance_has_client_schema_fallback(monkeypatch):
    from pai_mcp import server as m
    monkeypatch.setattr(m, "_api", lambda *a, **k: {"scopes": ["context:read"]})
    result = m.client_capabilities()
    assert "if it is exposed by this client" in result["owner_policy"]
    assert "only when it is present in this client's tool list" in result["addon_discovery"]
    assert "cached client tool list" in result["addon_discovery"]

def test_mcp_refuses_direct_control_plane(monkeypatch):
    from pai_mcp import server as m
    monkeypatch.setattr(m,"_api",lambda *a,**k: pytest.fail("forwarded forbidden task"))
    with pytest.raises(PermissionError,match="control-plane-only"):
        m.submit_task("oracle","exec",{"argv":["hostname"]})

def test_api_blocks_enrollment_submission_and_claim(tmp_path,monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH",str(tmp_path/"placement.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN","fixture-admin")
    monkeypatch.setenv("PAI_NODE_ENROLLMENT_TOKEN","fixture-enroll")
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app
    store=get_store()
    monkeypatch.setattr(middleware.token_manager,"store",store)
    headers={"Authorization":"Bearer fixture-admin"}
    enrollment={"X-Node-Enrollment-Token":"fixture-enroll"}
    with TestClient(app) as c:
        for node in ({"node_id":"oracle"},{"node_id":"alias","hostname":"hermes-network-vnic"},{"node_id":"alias","tailscale_ip":"100.124.153.66"}):
            assert c.post("/v1/nodes/register",headers=enrollment,json=node).status_code==403
        assert c.post("/v1/tasks",headers=headers,json={"target_node":"oracle","operation":"exec","payload":{"argv":["hostname"]}}).status_code==403
        # Existing registry entry from a pre-policy installation.
        store.register_node({"node_id":"legacy","hostname":"hermes-network-vnic","tier":"worker"},node_token="fixture-node")
        store.create_task({"task_id":"fixture-pending","target_node":"legacy","operation":"exec","payload":{"argv":["hostname"]},"required_scope":"terminal:execute","client_id":"fixture","user_identity":"owner","requires_approval":False})
        assert store.claim_next_task("legacy") is None
        assert c.post("/v1/nodes/legacy/tasks/next",headers={"Authorization":"Bearer fixture-node"}).status_code==403
        assert c.post("/v1/tasks",headers=headers,json={"target_node":"legacy","operation":"exec","payload":{"argv":["hostname"]}}).status_code==403
        assert c.get("/v1/nodes/legacy",headers=headers).json()["execution_allowed"] is False
        assert c.post("/v1/nodes/register",headers=enrollment,json={"node_id":"pi5","hostname":"raspberrypi","tier":"primary_worker","capabilities":["terminal"]}).status_code==200
        assert c.get("/v1/nodes/pi5",headers=headers).json()["execution_allowed"] is True
        assert c.post("/v1/tasks",headers=headers,json={"target_node":"pi5","operation":"exec","payload":{"argv":["hostname"]}}).status_code==202
        assert store.claim_next_task("pi5") is not None


def test_offline_workers_fail_closed(tmp_path,monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH",str(tmp_path/"offline.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN","fixture-admin")
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app
    store=get_store()
    monkeypatch.setattr(middleware.token_manager,"store",store)
    store.register_node({"node_id":"pi5","hostname":"raspberrypi","capabilities":["terminal"]},node_token="fixture-node")
    with store.connect() as db:
        db.execute("UPDATE nodes SET last_seen=NULL WHERE node_id='pi5'")
    headers={"Authorization":"Bearer fixture-admin"}
    with TestClient(app) as c:
        info=c.get("/v1/nodes",headers=headers).json()
        assert info["online_execution_nodes"]==[] and info["message"]=="No execution nodes are online."
        request={"target_node":"pi5","operation":"exec","payload":{"argv":["hostname"]}}
        r=c.post("/v1/tasks",headers=headers,json=request)
        assert r.status_code==409 and r.json()["detail"]=="No execution nodes are online."
        store.register_node({"node_id":"laptop","hostname":"laptop","capabilities":["terminal"]},node_token="fixture-other")
        assert c.get("/v1/nodes",headers=headers).json()["online_execution_nodes"]==["laptop"]
        assert c.post("/v1/tasks",headers=headers,json=request).status_code==409
        assert c.post("/v1/tasks",headers=headers,json={**request,"target_node":"laptop"}).status_code==202
