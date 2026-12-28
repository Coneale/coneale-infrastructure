"""MCP adapter delegates every operation to the authenticated API."""

import httpx

from pai_mcp.adapter import AVAILABLE_TOOLS, MCPProtocolAdapter


def test_adapter_forwards_scoped_bearer_and_maps_tool_calls():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"nodes": [{"node_id": "pi5"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = MCPProtocolAdapter("http://pai.test", "client-token", client)
    result = adapter.handle_tool_call("list_nodes", {})
    assert result["isError"] is False
    assert result["result"]["nodes"][0]["node_id"] == "pi5"
    assert seen[0].url.path == "/v1/nodes"
    assert seen[0].headers["authorization"] == "Bearer client-token"
    assert len(AVAILABLE_TOOLS) == 13


def test_unknown_mcp_tool_is_rejected_without_api_call():
    adapter = MCPProtocolAdapter(
        "http://pai.test",
        "client-token",
        httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={}))
        ),
    )
    assert adapter.handle_tool_call("run_root", {})["isError"] is True


def test_get_task_forwards_a_bounded_wait():
    seen = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: (seen.append(request) or httpx.Response(200, json={"status": "completed"}))
    ))
    adapter = MCPProtocolAdapter("http://pai.test", "client-token", client)
    result = adapter.handle_tool_call("get_task", {"task_id": "task-one", "wait_seconds": 12})
    assert result["isError"] is False
    assert seen[0].url.path == "/v1/tasks/task-one"
    assert seen[0].url.params["wait_seconds"] == "12.0"
    schema = next(tool["inputSchema"] for tool in AVAILABLE_TOOLS if tool["name"] == "get_task")
    assert schema["properties"]["wait_seconds"]["maximum"] == 30


def test_official_mcp_server_registers_expected_tools():
    from pai_mcp.server import server

    names = {tool.name for tool in server._tool_manager.list_tools()}
    assert names == {
        "list_nodes",
        "get_node_status",
        "preview_worker_placement",
        "submit_task",
        "browser_start",
        "browser_fetch",
        "browser_action",
        "desktop_action",
        "desktop_plan",
        "file_action",
        "file_transfer",
        "node_registration",
        "ssh_node_action",
        "desktop_result",
        "discover_addons",
        "list_shared_capabilities",
        "read_shared_skill",
        "read_owner_soul",
        "get_task",
        "get_task_logs",
        "list_tasks",
        "list_deployments",
        "cancel_task",
        "list_cloud_providers",
        "list_cloud_resources",
        "cloud_cli_status",
        "sync_cloud_provider",
        "query_context",
        "client_capabilities",
        "read_context_document",
        "remember_context",
        "save_workflow_checkpoint",
        "read_workflow_checkpoint",
        "list_integrations",
        "read_integration",
        "write_integration",
        "box_health_probe",
        "list_native_conversations",
        "read_native_conversation",
        "study_resume",
        "study_advance",
        "study_review_section",
        "study_extract_office_figure",
        "study_list_resources",
        "study_prepare_sources",
        "study_inspect_sources",
        "study_extract_figures",
        "study_get_generation_packet",
        "study_submit_section",
        "study_validate_notes",
        "study_package_notes",
        "study_get_job",
        "study_read_artifact",
        "study_result",
    }


def test_workflow_checkpoint_tools_have_revision_and_namespace_fields():
    save = next(tool for tool in AVAILABLE_TOOLS if tool["name"] == "save_workflow_checkpoint")
    assert set(save["inputSchema"]["required"]) == {"workflow_id", "record"}
    assert save["inputSchema"]["properties"]["record"]["properties"]["revision"]["minimum"] == 0
    read = next(tool for tool in AVAILABLE_TOOLS if tool["name"] == "read_workflow_checkpoint")
    assert "workflow_id" in read["inputSchema"]["required"]


def test_workflow_checkpoint_adapter_uses_scoped_api_paths():
    seen = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: (seen.append(request) or httpx.Response(200, json={"revision": 1}))
    ))
    adapter = MCPProtocolAdapter("http://pai.test", "scoped-token", client)
    record = {"revision": 0, "objective": "test", "status": "running"}
    adapter.handle_tool_call("save_workflow_checkpoint", {"workflow_id": "test-1", "record": record})
    adapter.handle_tool_call("read_workflow_checkpoint", {"workflow_id": "test-1"})
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v1/context/workflows/test-1"
    assert seen[0].read() == b'{"revision":0,"objective":"test","status":"running"}'
    assert seen[1].method == "GET"
    assert seen[1].url.path == "/v1/context/workflows/test-1"


def test_mcp_reverse_proxy_host_allowlist_keeps_rebinding_protection(monkeypatch):
    from pai_mcp.server import _mcp_transport_security

    monkeypatch.setenv("PAI_MCP_ALLOWED_HOSTS", "hermes-agent.tailnet.example,api.example.test:8443")
    settings = _mcp_transport_security()

    assert settings.enable_dns_rebinding_protection is True
    assert "127.0.0.1:*" in settings.allowed_hosts
    assert "localhost:*" in settings.allowed_hosts
    assert "hermes-agent.tailnet.example" in settings.allowed_hosts
    assert "api.example.test:8443" in settings.allowed_hosts
    assert settings.allowed_origins == []


def test_mcp_reverse_proxy_host_allowlist_rejects_wildcards(monkeypatch):
    from pai_mcp.server import _mcp_transport_security

    monkeypatch.setenv("PAI_MCP_ALLOWED_HOSTS", "*.example.test")

    try:
        _mcp_transport_security()
    except ValueError as exc:
        assert "exact DNS names" in str(exc)
    else:
        raise AssertionError("wildcard MCP hosts must remain disallowed")
