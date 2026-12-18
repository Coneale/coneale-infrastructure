import asyncio
import pytest
from pai_mcp import integrations as m

def test_requires_existing_context_scope():
    with pytest.raises(PermissionError):
        m._custom_registry_request({"client_id":"fixture","scopes":[]},"list")
    assert m.list_custom_integrations({"client_id":"fixture","scopes":[]})==[]

def test_registry_discovery_is_safe_when_broker_is_not_configured(monkeypatch, tmp_path):
    # Exercise the authorized discovery path even when the optional broker has
    # not been provisioned. This caught a missing Path import in production.
    monkeypatch.setattr(m, "Path", lambda _path: tmp_path / "missing-token")
    identity={"client_id":"fixture","scopes":["context:read"]}
    assert m.list_custom_integrations(identity)==[]

def test_mcp_integration_discovery_works_without_optional_broker(monkeypatch, tmp_path):
    from pai_mcp import server

    monkeypatch.setattr(m, "Path", lambda _path: tmp_path / "missing-token")
    monkeypatch.setattr(server, "client_capabilities", lambda: {
        "client_id":"fixture", "scopes":["context:read", "beeper:read"]
    })
    result=server.list_integrations()
    assert any(row["name"] == "beeper" for row in result["integrations"])
    assert result["custom_registry"]["status"] == "not_configured"
    assert result["custom_registry"]["error_code"] == "broker_token_missing"

def test_custom_registry_snapshot_distinguishes_missing_broker_token(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "Path", lambda _path: tmp_path / "missing-broker-token")
    identity = {"client_id": "fixture", "scopes": ["integrations:read"]}
    rows, status = m.custom_integrations_snapshot(identity)
    assert rows == []
    assert status == {
        "status": "not_configured",
        "configured": False,
        "visible_count": 0,
        "error_code": "broker_token_missing",
    }


def test_custom_registry_snapshot_distinguishes_unavailable_broker(monkeypatch, tmp_path):
    token = tmp_path / "broker-token"
    token.write_text("fixture-token-not-used")
    monkeypatch.setattr(m, "Path", lambda _path: token)
    monkeypatch.setattr(m, "_custom_registry_request", lambda *args: (_ for _ in ()).throw(RuntimeError("offline")))
    identity = {"client_id": "fixture", "scopes": ["integrations:read"]}
    rows, status = m.custom_integrations_snapshot(identity)
    assert rows == []
    assert status["status"] == "unavailable"
    assert status["configured"] is True
    assert status["error_code"] == "broker_unavailable"


def test_custom_registry_snapshot_reports_ready_empty_for_this_client(monkeypatch, tmp_path):
    token = tmp_path / "broker-token"
    token.write_text("fixture-token-not-used")
    monkeypatch.setattr(m, "Path", lambda _path: token)
    monkeypatch.setattr(m, "_custom_registry_request", lambda *args: [])
    identity = {"client_id": "fixture", "scopes": ["integrations:read"]}
    rows, status = m.custom_integrations_snapshot(identity)
    assert rows == []
    assert status == {
        "status": "ready_empty",
        "configured": True,
        "visible_count": 0,
        "error_code": None,
    }


def test_custom_invocation_bound_to_authenticated_identity(monkeypatch):
    seen=[]
    def fake(identity,action,payload):
        seen.append((identity,action,payload))
        return {"result":"fixture"}
    monkeypatch.setattr(m,"_custom_registry_request",fake)
    identity={"client_id":"oauth-fixture","scopes":["context:read"]}
    assert asyncio.run(m.call_custom_integration(identity,"custom-docs","search",{"q":"hello"}))["result"]=="fixture"
    assert seen==[(identity,"call",{"name":"custom-docs","tool":"search","arguments":{"q":"hello"},"mode":"read"})]

def test_custom_write_requires_scope_and_carries_explicit_mode(monkeypatch):
    seen=[]
    monkeypatch.setattr(m,"_custom_registry_request",lambda identity,action,payload: seen.append((identity,action,payload)) or {"ok":True})
    with pytest.raises(PermissionError):
        asyncio.run(m.call_custom_integration({"client_id":"client","scopes":["context:read"]},"custom-demo","send",{},mode="write"))
    identity={"client_id":"client","scopes":["context:read","integrations:write"]}
    assert asyncio.run(m.call_custom_integration(identity,"custom-demo","send",{"text":"fixture"},mode="write"))=={"ok":True}
    assert seen==[(identity,"call",{"name":"custom-demo","tool":"send","arguments":{"text":"fixture"},"mode":"write"})]

def test_external_mcp_write_tool_routes_only_custom_integrations_through_registry(monkeypatch):
    from pai_mcp import server
    identity={"client_id":"client","scopes":["integrations:write"]}
    seen=[]
    monkeypatch.setattr(server,"client_capabilities",lambda:identity)
    monkeypatch.setattr(server,"call_custom_integration",lambda *args,**kwargs: asyncio.sleep(0,result={"ok":True}) if seen.append((args,kwargs)) is None else None)
    assert asyncio.run(server.write_integration("custom-demo","send",{"text":"fixture"}))=={"ok":True}
    assert seen==[((identity,"custom-demo","send",{"text":"fixture"}),{"mode":"write"})]
