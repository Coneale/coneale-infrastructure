import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import pytest
from pai_mcp import integrations
from pai_mcp.integrations import available_integrations, call_readonly, call_beeper_write, SERVICES

def test_federation_scopes_and_opt_in(monkeypatch):
    monkeypatch.setenv("PAI_BOX_MCP_TOKEN", "synthetic-test-token")
    assert available_integrations(set()) == {"integrations": []}
    record = available_integrations({"box:read"})["integrations"][0]
    assert record == {"name": "box", "configured": True, "allowed_tools": ["box_list"]}
    with pytest.raises(PermissionError):
        asyncio.run(call_readonly("box", "box_list", {}, {"beeper:read"}))
    with pytest.raises(PermissionError):
        asyncio.run(call_readonly("box", "shell", {}, {"box:read"}))
    with pytest.raises(PermissionError):
        asyncio.run(call_readonly("beeper", "send_message", {}, {"beeper:read"}))
    with pytest.raises(ValueError):
        asyncio.run(call_readonly("http://untrusted.example", "box_list", {}, {"box:read"}))


def test_oracle_beeper_is_opt_in_and_has_separate_read_write_scopes(monkeypatch):
    assert "beeper" not in SERVICES
    monkeypatch.setattr(integrations, "_beeper_executor_ready", lambda: False)
    assert available_integrations({"beeper:read"}) == {"integrations": [{
        "name": "beeper", "configured": False, "transport": "restricted-oracle-cli",
        "allowed_tools": sorted(integrations._BEEPER_READ_TOOLS), "status": "executor_not_installed",
        "write_guidance": integrations._WRITE_GUIDANCE,
    }]}
    write_tools = set(available_integrations({"beeper:read", "beeper:write"})["integrations"][0]["allowed_tools"])
    assert integrations._BEEPER_WRITE_TOOLS <= write_tools
    write_only = available_integrations({"beeper:write"})["integrations"][0]["allowed_tools"]
    assert set(write_only) == set(integrations._BEEPER_WRITE_TOOLS)
    assert "get_accounts" not in write_only
    with pytest.raises(PermissionError):
        asyncio.run(call_beeper_write("send_message", {"chat_id": "fixture"}, {"nodes:admin"}))
    with pytest.raises(PermissionError):
        asyncio.run(call_beeper_write("send_message", {"chat_id": "fixture"}, {"beeper:read"}))
    with pytest.raises(PermissionError):
        asyncio.run(call_beeper_write("delete_message", {"chat_id": "fixture"}, {"beeper:write"}))
    with pytest.raises(RuntimeError, match="CLI executor is not installed"):
        asyncio.run(call_beeper_write("send_message", {"chat_id": "fixture", "text": "x",
                                                     "request_id": str(uuid.uuid4())}, {"beeper:write"}))


def test_cli_read_uses_fixed_ssh_target_and_json_stdin(monkeypatch, tmp_path):
    monkeypatch.setattr(integrations, "_BEEPER_KEY", tmp_path / "key")
    monkeypatch.setattr(integrations, "_BEEPER_KNOWN_HOSTS", tmp_path / "known_hosts")
    integrations._BEEPER_KEY.write_text("fixture")
    integrations._BEEPER_KNOWN_HOSTS.write_text("fixture")
    calls=[]
    monkeypatch.setattr(integrations.subprocess, "run", lambda argv, **kwargs: calls.append((argv, kwargs)) or
                        SimpleNamespace(returncode=0, stdout=b'{"ok":true,"result":{"accounts":[]}}'))
    out=integrations._call_beeper_cli("get_accounts", {})
    argv, kwargs=calls[0]
    assert out == {"accounts": []}
    assert argv[-1] == "ubuntu@10.0.1.152"
    assert "-i" in argv and str(integrations._BEEPER_KEY) in argv
    assert "send" not in argv and "--target" not in argv
    assert kwargs["input"] == b'{"tool":"get_accounts","arguments":{}}'
    assert kwargs["timeout"] == integrations._BEEPER_SSH_TIMEOUT_SECONDS
    assert kwargs["stderr"] is integrations.subprocess.DEVNULL


def test_beeper_reads_get_a_bounded_ssh_window(monkeypatch, tmp_path):
    monkeypatch.setattr(integrations, "_BEEPER_KEY", tmp_path / "key")
    monkeypatch.setattr(integrations, "_BEEPER_KNOWN_HOSTS", tmp_path / "known_hosts")
    integrations._BEEPER_KEY.write_text("fixture")
    integrations._BEEPER_KNOWN_HOSTS.write_text("fixture")
    calls = []
    monkeypatch.setattr(integrations.subprocess, "run", lambda argv, **kwargs: calls.append(kwargs) or
                        SimpleNamespace(returncode=0, stdout=b'{"ok":true,"result":{"messages":[]}}'))
    integrations._call_beeper_cli("list_messages", {"chat_id": "chat-1", "limit": 20})
    assert calls[0]["timeout"] == integrations._BEEPER_SSH_TIMEOUT_SECONDS


def test_cli_read_rejects_shell_or_unknown_tool_before_ssh(monkeypatch):
    monkeypatch.setattr(integrations, "_beeper_executor_ready", lambda: True)
    monkeypatch.setattr(integrations.subprocess, "run", lambda *a, **k: pytest.fail("SSH must not run"))
    with pytest.raises(PermissionError):
        integrations._call_beeper_cli("shell", {"command": "id"})
    with pytest.raises(ValueError):
        integrations._call_beeper_cli("search_chats", {"query": "x", "command": "id"})


def test_beeper_read_retries_transient_timeout_while_write_never_retries(monkeypatch, tmp_path):
    monkeypatch.setattr(integrations, "_BEEPER_KEY", tmp_path / "key")
    monkeypatch.setattr(integrations, "_BEEPER_KNOWN_HOSTS", tmp_path / "known_hosts")
    integrations._BEEPER_KEY.write_text("fixture")
    integrations._BEEPER_KNOWN_HOSTS.write_text("fixture")
    monkeypatch.setattr(integrations.time, "sleep", lambda *_: None)

    read_calls = 0

    def fake_read_ssh(argv, **kwargs):
        nonlocal read_calls
        read_calls += 1
        if read_calls == 1:
            raise integrations.subprocess.TimeoutExpired(argv, 90)
        return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"result":{"data":[]}}')

    monkeypatch.setattr(integrations.subprocess, "run", fake_read_ssh)
    res = asyncio.run(call_readonly("beeper", "list_chats", {"limit": 5}, {"beeper:read"}))
    assert res["result"] == {"data": []}
    assert read_calls == 2

    write_calls = 0

    def fake_write_ssh(argv, **kwargs):
        nonlocal write_calls
        write_calls += 1
        raise integrations.subprocess.TimeoutExpired(argv, 70)

    monkeypatch.setattr(integrations.subprocess, "run", fake_write_ssh)
    with pytest.raises(RuntimeError, match="timed out"):
        asyncio.run(
            call_beeper_write(
                "send_message",
                {"chat_id": "c1", "text": "hello", "request_id": str(uuid.uuid4())},
                {"beeper:write"},
            )
        )
    assert write_calls == 1
    health = integrations.beeper_health_status(run_probe=False)
    assert health["state"] == "timed_out"
    assert health["recent_error_rate"] is not None


def test_hot_path_avoids_redundant_probes_and_annotates_task_states(monkeypatch, tmp_path):
    from pai_mcp import integrations, server as srv

    key = tmp_path / "k"
    kh = tmp_path / "kh"
    key.write_text("k")
    kh.write_text("kh")
    monkeypatch.setattr(integrations, "_BEEPER_KEY", key)
    monkeypatch.setattr(integrations, "_BEEPER_KNOWN_HOSTS", kh)

    probe_calls = 0

    def fake_ssh(tool, args, *, timeout_seconds):
        nonlocal probe_calls
        probe_calls += 1
        return {"status": "connected_operational", "account_count": 2, "data": []}

    monkeypatch.setattr(integrations, "_beeper_ssh_call", fake_ssh)
    integrations.beeper_health_status(run_probe=True)
    assert probe_calls == 1
    # Warm available_integrations() uses cached health without forcing another SSH probe
    res = integrations.available_integrations({"beeper:read"}, include_live_health=True)
    assert probe_calls == 1
    assert res["integrations"][0]["status"] == "connected_operational"

    # Per-request auth_identity_var avoids extra client_capabilities HTTP fan-out
    monkeypatch.setattr(srv, "client_capabilities", lambda: (_ for _ in ()).throw(AssertionError("should not call client_capabilities")))
    tok = srv.auth_identity_var.set({"user": "owner", "client_id": "ext", "scopes": ["beeper:read"]})
    try:
        out = asyncio.run(srv.read_integration("beeper", "get_accounts", {}))
        assert out["result"]["account_count"] == 2
    finally:
        srv.auth_identity_var.reset(tok)

    assert srv._annotate_task_guidance({"status": "queued"})["workflow_classification"] == "QUEUED"
    assert srv._annotate_task_guidance({"status": "running"})["workflow_classification"] == "RUNNING"
    assert srv._annotate_task_guidance({"status": "completed"})["workflow_classification"] == "COMPLETED"
    assert srv._annotate_task_guidance({"status": "failed", "error": "No active workspace selected"})["workflow_classification"] == "RECOVERABLE_CONFIGURATION_ERROR"
    assert srv._annotate_task_guidance({"status": "failed", "error": "401 unauthorized"})["workflow_classification"] == "AUTHORIZATION_REQUIRED"


@pytest.mark.parametrize("parent", [None, "parent"])
def test_interactive_send_and_reply(monkeypatch, tmp_path, parent):
    from integrations.beeper import cli_executor as executor
    calls = []
    monkeypatch.setattr(integrations, "_call_beeper_cli", lambda tool, args, **kwargs: executor.execute(tool, args))
    monkeypatch.setattr(executor, "IDEMPOTENCY_DB", tmp_path / "state" / "ops.db")
    monkeypatch.setattr(executor, "_run", lambda argv, **kw: calls.append(argv) or b'{"messageID":"ok"}')
    args = dict(chat_id="group", text="fixture", reply_to=parent, request_id=str(uuid.uuid4()))

    def invoke(scopes):
        return asyncio.run(call_beeper_write("send_message", args, scopes))["result"]

    with pytest.raises(PermissionError, match="beeper:write"):
        invoke({"beeper:read", "integrations:write"})
    assert not calls
    assert invoke({"beeper:write"})["message_id"] == "ok"
    assert invoke({"beeper:write"})["duplicate_request"]
    assert len(calls) == 1 and ("--reply-to=parent" in calls[0]) == bool(parent)

    args["request_id"] = str(uuid.uuid4())

    def fail(*a, **kw):
        calls.append(None)
        raise executor.RequestError("timeout", "Timed out")

    monkeypatch.setattr(executor, "_run", fail)
    for code in ("timeout", "operation_uncertain"):
        with pytest.raises(executor.RequestError) as err:
            invoke({"beeper:write"})
        assert err.value.code == code
    assert len(calls) == 2
