"""Thin MCP-to-Personal-AI API adapter; authorization remains in the API."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

AVAILABLE_TOOLS = [
    {
        "name": "list_nodes",
        "description": "List registered managed nodes and status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_node_status",
        "description": "Get a managed node's status.",
        "inputSchema": {
            "type": "object",
            "properties": {"node_id": {"type": "string"}},
            "required": ["node_id"],
        },
    },
    {
        "name": "submit_task",
        "description": "Submit an authenticated worker task; Oracle is control-plane-only; destructive tasks require approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string"},
                "operation": {"type": "string"},
                "payload": {"type": "object"},
                "reason": {"type": "string", "maxLength": 300},
                "expected_consequences": {"type": "string", "maxLength": 300},
            },
            "required": ["node_id", "operation", "payload"],
        },
    },
    {
        "name": "get_task",
        "description": "Get task status and result. Optional wait_seconds performs a bounded long-poll for a state change (0-30 seconds).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 30},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "get_task_logs",
        "description": "Retrieve bounded streaming log chunks and progress for an owned task.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "after_seq": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "list_tasks",
        "description": "List recent tasks and statuses visible to the authenticated client.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "target_node": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "name": "cancel_task",
        "description": "Request cancellation of a pending, queued, or running task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "query_context",
        "description": "Search explicitly indexed personal context.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        },
    },
    {"name": "client_capabilities", "description": "Inspect authenticated scopes.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "read_context_document", "description": "Read a bounded memory page.", "inputSchema": {"type": "object", "properties": {"document_id": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}}, "required": ["document_id"]}},
    {"name": "remember_context", "description": "Save explicitly owner-approved memory.", "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}, "kind": {"type": "string"}, "owner_confirmed": {"type": "boolean"}}, "required": ["title", "body", "owner_confirmed"]}},
    {"name": "save_workflow_checkpoint", "description": "Create or revision-checkpoint your own compact durable workflow state. Do not include secrets or raw tool output.", "inputSchema": {"type": "object", "properties": {"workflow_id": {"type": "string", "maxLength": 128}, "record": {"type": "object", "properties": {"revision": {"type": "integer", "minimum": 0}, "objective": {"type": "string", "maxLength": 2000}, "status": {"type": "string", "enum": ["planned", "running", "approval_required", "blocked", "completed", "failed", "rejected", "expired", "cancelled"]}, "completed": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "pending": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "next_action": {"type": "string", "maxLength": 2000}, "references": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "artifact_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "task_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "dependencies": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "repositories": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "acceptance": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 50}, "blockers": {"type": "array", "items": {"type": "string"}, "maxItems": 50}}, "required": ["revision", "objective", "status"], "additionalProperties": False}}, "required": ["workflow_id", "record"]}},
    {"name": "read_workflow_checkpoint", "description": "Read your own workflow checkpoint by id; checkpoints are isolated by OAuth client and owner identity.", "inputSchema": {"type": "object", "properties": {"workflow_id": {"type": "string", "maxLength": 128}}, "required": ["workflow_id"]}},
]


class MCPProtocolAdapter:
    def __init__(
        self,
        api_base_url: str = "https://api.hermes.bchbenjamin.in",
        client_token: str = "",
        http_client: httpx.Client | None = None,
    ):
        self.api_base_url = api_base_url.rstrip("/")
        self.client_token = client_token
        self.http = http_client or httpx.Client(
            timeout=httpx.Timeout(45.0, connect=10.0), trust_env=False
        )

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        client_token: str | None = None,
    ) -> dict[str, Any]:
        token = client_token or self.client_token
        if not token:
            raise RuntimeError("A client-scoped Personal AI API token is required")
        response = self.http.request(
            method,
            self.api_base_url + path,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )
        response.raise_for_status()
        return response.json() if response.content else {"status": "ok"}

    def handle_tools_list(self):
        return AVAILABLE_TOOLS

    def handle_tool_call(
        self, tool_name: str, arguments: dict[str, Any], client_token: str | None = None
    ):
        routes = {
            "client_capabilities": ("GET", "/v1/auth/me", None),
            "remember_context": ("POST", "/v1/context/remember", arguments),
            "save_workflow_checkpoint": (
                "POST",
                f"/v1/context/workflows/{quote(str(arguments.get('workflow_id', '')), safe='')}",
                arguments.get("record", {}),
            ),
            "read_workflow_checkpoint": (
                "GET",
                f"/v1/context/workflows/{quote(str(arguments.get('workflow_id', '')), safe='')}",
                None,
            ),
            "read_context_document": (
                "GET",
                f"/v1/context/documents/{quote(str(arguments.get('document_id', '')), safe='')}?offset={int(arguments.get('offset', 0))}&limit={int(arguments.get('limit', 12000))}",
                None,
            ),
            "list_nodes": ("GET", "/v1/nodes", None),
            "get_node_status": (
                "GET",
                f"/v1/nodes/{arguments.get('node_id', '')}",
                None,
            ),
            "submit_task": (
                "POST",
                "/v1/tasks",
                {
                    "target_node": arguments.get("node_id"),
                    "operation": arguments.get("operation"),
                    "payload": arguments.get("payload", {}),
                    "reason": arguments.get("reason"),
                    "expected_consequences": arguments.get("expected_consequences"),
                },
            ),
            "get_task": (
                "GET",
                f"/v1/tasks/{quote(str(arguments.get('task_id', '')), safe='')}?wait_seconds={float(arguments.get('wait_seconds', 0))}",
                None,
            ),
            "get_task_logs": (
                "GET",
                f"/v1/tasks/{quote(str(arguments.get('task_id', '')), safe='')}/logs?after_seq={int(arguments.get('after_seq', 0))}&limit={int(arguments.get('limit', 100))}",
                None,
            ),
            "list_tasks": (
                "GET",
                "/v1/tasks?"
                + "&".join(
                    p
                    for p in [
                        f"limit={int(arguments.get('limit', 20))}",
                        f"status={quote(str(arguments['status']), safe='')}" if arguments.get("status") else "",
                        f"target_node={quote(str(arguments['target_node']), safe='')}" if arguments.get("target_node") else "",
                    ]
                    if p
                ),
                None,
            ),
            "cancel_task": (
                "POST",
                f"/v1/tasks/{quote(str(arguments.get('task_id', '')), safe='')}/cancel",
                None,
            ),
            "query_context": (
                "POST",
                "/v1/context/query",
                {
                    "query": arguments.get("query", ""),
                    "limit": arguments.get("limit", 10),
                },
            ),
        }
        if tool_name not in routes:
            return {"error": f"Unknown tool: {tool_name}", "isError": True}
        method, path, payload = routes[tool_name]
        try:
            return {
                "result": self._request(method, path, payload, client_token),
                "isError": False,
            }
        except httpx.HTTPStatusError as exc:
            return {
                "error": f"Personal AI API returned HTTP {exc.response.status_code}",
                "status_code": exc.response.status_code,
                "isError": True,
            }
