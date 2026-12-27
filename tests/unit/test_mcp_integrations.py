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
        "write_guidance": integrations._WRITE_GUIDANCE,
        "allowed_tools": sorted(integrations._BEEPER_READ_TOOLS), "status": "executor_not_installed",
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


@pytest.mark.parametrize("parent", [None, "parent"])
def test_interactive_send_and_reply(monkeypatch, tmp_path, parent):
    from integrations.beeper import cli_executor as executor
    calls = []
    monkeypatch.setattr(integrations, "_call_beeper_cli", executor.execute)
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
