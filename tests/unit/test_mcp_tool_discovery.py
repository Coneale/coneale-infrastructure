"""Unit tests for MCP tool discovery consistency, schema completeness, and capability reporting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pai_mcp import server


def test_all_registered_tools_have_valid_schemas_and_scope_mappings():
    tools = server.server._tool_manager.list_tools()
    tool_names = [t.name for t in tools]
    assert len(tool_names) >= 50
    for t in tools:
        schema = t.parameters
        assert isinstance(schema, dict)
        assert schema.get("type") == "object"
        assert isinstance(schema.get("properties"), dict)
        assert t.name in server._TOOL_SCOPE_REQUIREMENTS, f"Missing scope mapping for tool {t.name}"


def test_client_capabilities_reports_accurate_tool_breakdown(monkeypatch):
    def fake_api(method: str, path: str, payload=None):
        if path == "/v1/auth/me":
            return {
                "client_id": "oauth-test-client",
                "client_type": "external-brain",
                "user": "hermes-owner",
                "scopes": ["nodes:read", "context:read", "terminal:execute", "beeper:read"],
            }
        if path == "/v1/nodes":
            return {"nodes": [{"node_id": "instabox", "status": "offline", "tier": "worker", "last_seen": "2026-12-15"}]}
        if path == "/v1/cloud/summary":
            return {"providers": [{"provider": "render", "auth_state": "authorization_required"}]}
        raise AssertionError(path)

    monkeypatch.setattr(server, "_api", fake_api)
    caps = server.client_capabilities()
    assert caps["server_tool_count"] == len(caps["server_tools"])
    assert caps["permitted_tool_count"] < caps["server_tool_count"]
    assert "list_cloud_providers" in caps["permitted_tools"]
    assert "list_deployments" in caps["permitted_tools"]
    assert "cancel_task" in caps["requires_additional_authorization"]
    assert "sync_cloud_provider" in caps["requires_additional_authorization"]
    assert "owner_maintenance" in caps["policy_excluded_tools"]
    assert caps["temporarily_unavailable"]["offline_nodes"][0]["node_id"] == "instabox"
    assert caps["temporarily_unavailable"]["unready_providers"][0]["provider"] == "render"
    assert caps["protocol_negotiation"]["latest_supported"] == server.LATEST_PROTOCOL_VERSION
    assert "Refresh" in caps["connector_sync_guidance"]


def test_mcp_submit_task_forwards_timeout_and_validates_nested_timeout_seconds(monkeypatch):
    captured = {}

    def fake_api(method: str, path: str, payload=None):
        captured["method"] = method
        captured["path"] = path
        captured["payload"] = payload
        return {"task_id": "task_nested_timeout", "status": "queued", "timeout_seconds": payload.get("timeout_seconds") or payload["payload"].get("timeout_seconds")}

    monkeypatch.setattr(server, "_api", fake_api)
    res = server.submit_task(
        "pi5",
        "shell",
        {"command": "echo ok", "timeout_seconds": 120},
    )
    assert res["timeout_seconds"] == 120
    assert captured["payload"]["payload"]["timeout_seconds"] == 120

    res2 = server.submit_task("pi5", "shell", {"command": "echo ok"}, timeout_seconds=180)
    assert res2["timeout_seconds"] == 180
    assert captured["payload"]["timeout_seconds"] == 180

    with pytest.raises(ValueError):
        server.submit_task("pi5", "shell", {"command": "echo ok", "timeout": 60, "timeout_seconds": 120})


def test_legacy_simular_box_is_marked_optional_not_active_dependency():
    catalog_path = Path(__file__).parents[2] / "pai_mcp" / "capability_catalog.json"
    catalog = json.loads(catalog_path.read_text())
    row = next(item for item in catalog["capabilities"] if item["id"] == "simular_box")
    assert row.get("optional") is True
    assert "legacy-optional" in row.get("state", "")
