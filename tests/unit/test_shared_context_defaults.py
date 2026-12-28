from personal_ai_api.routes.context import ExternalMemoryBody, WorkflowCheckpointBody


def test_new_owner_approved_conversation_summary_defaults_to_owner_shared():
    body = ExternalMemoryBody(
        title="Project handoff",
        body="Verified outcome and next action",
        kind="conversation",
        owner_confirmed=True,
    )
    assert body.visibility == "owner_shared"


def test_workflow_checkpoint_defaults_to_owner_shared():
    body = WorkflowCheckpointBody(
        revision=0,
        objective="Continue infrastructure implementation",
        status="running",
    )
    assert body.visibility == "owner_shared"


def test_session_specific_context_can_still_be_private():
    summary = ExternalMemoryBody(
        title="Session-only note",
        body="Temporary local detail",
        kind="conversation",
        owner_confirmed=True,
        visibility="client_private",
    )
    checkpoint = WorkflowCheckpointBody(
        revision=1,
        objective="Private experiment",
        status="running",
        visibility="client_private",
    )
    assert summary.visibility == checkpoint.visibility == "client_private"


def test_store_default_is_owner_shared_and_explicit_private_remains_isolated(tmp_path):
    from control_plane.storage import SQLiteStore

    store = SQLiteStore(str(tmp_path / "workflow.sqlite"))
    row = {"revision": 0, "objective": "Review13 handoff", "status": "running"}
    store.save_workflow("client-a", "owner", "review13", row)
    assert store.get_workflow("client-b", "owner", "review13") is not None
    store.save_workflow(
        "client-a", "owner", "private", {**row, "visibility": "client_private"}
    )
    assert store.get_workflow("client-b", "owner", "private") is None


def test_terminal_tool_result_returns_publish_handoff_obligation():
    from pai_mcp.server import _annotate_task_guidance

    result = _annotate_task_guidance(
        {"status": "completed", "workflow_classification": "COMPLETED"}
    )
    assert result["context_handoff"]["default_visibility"] == "owner_shared"
    assert "failed memory writes" in result["context_handoff"]["next_action"]


def test_shared_and_native_guidance_stays_identical():
    from pathlib import Path
    import hashlib
    import json

    root = Path(__file__).resolve().parents[2]
    for name in ("shared-context", "worker-routing"):
        native = (root / "integrations/hermes/skills" / name / "SKILL.md").read_bytes()
        shared = root / "pai_mcp/shared_skills" / name
        assert native == (shared / "SKILL.md").read_bytes()
        assert (
            hashlib.sha256(native).hexdigest()
            == json.loads((shared / "UPSTREAM.json").read_text())["sha256"]
        )
