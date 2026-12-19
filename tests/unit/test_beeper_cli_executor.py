import base64
import json
import uuid

import pytest

from integrations.beeper import cli_executor as m


def test_read_commands_use_fixed_target_and_reject_extra_flags():
    args = m.command("search_chats", {"query": "Jonsi; touch /tmp/no", "limit": 5})
    assert args[:3] == ["chats", "search", "--target=coneale-tasks"] or args[0:2] == ["chats", "search"]
    assert "--read-only" in args and any("touch /tmp/no" in item for item in args)
    with pytest.raises(m.RequestError):
        m.command("search_chats", {"query": "x", "target": "other"})
    with pytest.raises(m.RequestError):
        m.command("accounts_remove", {"account": "x"})


def test_write_arguments_have_a_single_private_file_placeholder():
    request_id = str(uuid.uuid4())
    msg = m.command("send_message", {"chat_id": "chat-id", "text": "safe text", "request_id": request_id})
    assert "--to=chat-id" in msg and "--message=safe text" in msg
    assert "--read-only" not in msg and "--wait" in msg
    content = base64.b64encode(b"fixture").decode()
    upload = m.command("upload_file", {"chat_id": "chat-id", "filename": "../report.pdf",
                                       "content_base64": content, "request_id": request_id,
                                       "caption": "fixture"})
    assert upload.count("--file=__CONEALE_PRIVATE_UPLOAD__") == 1
    assert "--filename=report.pdf" in upload and "--caption=fixture" in upload
    m._cli_path = lambda: "/fixed/beeper"
    actual = m._command_for_upload(upload, "/tmp/private-upload")
    assert "--file=/tmp/private-upload" in actual and "__CONEALE_PRIVATE_UPLOAD__" not in " ".join(actual)
    assert actual[0] == "send"  # _run adds the executable exactly once.


def test_search_chats_cli_fallback_accepts_account_filter():
    argv = m.command("search_chats", {"query": "Beeper", "limit": 5, "account": "matrix"})
    assert "--account=matrix" in argv
    assert argv[-2:] == ["--", "Beeper"]


def test_manifest_backed_read_surface_and_group_message_targeting():
    assert {"list_chats", "show_account", "list_contacts", "get_contact",
            "get_message", "message_context", "download_attachment"} <= m.READ_TOOLS
    assert m.command("list_chats", {"limit": 10, "account": "whatsapp"})[:2] == ["chats", "list"]
    group_id = "!group:beeper.local"
    assert "--chat=" + group_id in m.command("list_messages", {"chat_id": group_id, "limit": 5})
    assert "--id=msg-1" in m.command("message_context", {
        "chat_id": group_id, "message_id": "msg-1", "before": 3, "after": 4,
    })
    contact_args = m.command("list_contacts", {"query": "Alice", "account": "whatsapp"})
    assert "--account=whatsapp" in contact_args and contact_args[-2:] == ["--", "Alice"]


def test_slow_history_and_attachment_reads_have_aligned_bounded_timeouts(monkeypatch):
    for tool, arguments in (
        ("list_messages", {"chat_id": "chat-1", "limit": 20}),
        ("search_messages", {"query": "lecture", "limit": 10}),
        ("download_attachment", {"url": "mxc://beeper/media-1"}),
    ):
        argv = m.command(tool, arguments)
        assert "--timeout=75s" in argv

    quick = m.command("get_accounts", {})
    assert "--timeout=75s" in quick
    write = m.command("send_message", {
        "chat_id": "chat-1", "text": "hello", "request_id": str(uuid.uuid4()),
    })
    assert "--timeout=55s" in write

    monkeypatch.setattr(m, "_cli_path", lambda: "/fixed/beeper")
    observed = []
    monkeypatch.setattr(m, "_run", lambda argv, timeout=60, **kwargs: observed.append(timeout) or b"{}")
    result = m.execute("list_messages", {"chat_id": "chat-1", "limit": 20})
    assert observed == [80]
    assert result == {"tool": "list_messages", "result": {}}


def test_list_messages_returns_sort_key_cursors_for_real_pagination(monkeypatch):
    monkeypatch.setattr(m, "_cli_path", lambda: "/fixed/beeper")
    page = {"data": [
        {"id": "newer", "sortKey": "300"},
        {"id": "middle", "sortKey": "200"},
        {"id": "older", "sortKey": "100"},
    ]}
    response = {"success": True, "data": page}
    monkeypatch.setattr(m, "_run", lambda *args, **kwargs: json.dumps(response).encode())
    result = m.execute("list_messages", {"chat_id": "chat-1", "limit": 3})
    assert result["oldest_cursor"] == "100"
    assert result["newest_cursor"] == "300"
    assert result["returned_count"] == result["requested_limit"] == 3
    assert result["result"] == response

    older = m.command("list_messages", {
        "chat_id": "chat-1", "limit": 3,
        "before_cursor": result["oldest_cursor"],
    })
    newer = m.command("list_messages", {
        "chat_id": "chat-1", "limit": 3,
        "after_cursor": result["newest_cursor"],
    })
    assert "--before-cursor=100" in older
    assert "--after-cursor=300" in newer


def test_normal_mutations_are_write_scoped_and_idempotency_bound():
    rid = str(uuid.uuid4())
    assert "--reply-to=parent" in m.command("send_message", {
        "chat_id": "group", "text": "reply", "reply_to": "parent", "request_id": rid,
    })
    assert "--title=Study Group" in m.command("start_chat", {
        "user": "group-user", "title": "Study Group", "request_id": rid,
    })
    reaction_argv = m.command("send_reaction", {
        "chat_id": "group", "message_id": "msg-1", "reaction": "👍", "request_id": rid,
    })
    assert "send" in reaction_argv and "react" in reaction_argv
    assert "--id=msg-1" in reaction_argv and "--transaction=" + rid not in reaction_argv
    assert "--level=low" in m.command("set_priority", {
        "chat_id": "group", "level": "low", "request_id": rid,
    })
    for tool in ("start_chat", "send_reaction", "edit_message", "archive_chat", "set_priority"):
        assert tool in m.WRITE_TOOLS
    for tool in ("messages_delete", "accounts_remove", "profile_reset"):
        assert tool not in m.READ_TOOLS | m.WRITE_TOOLS
    with pytest.raises(m.RequestError):
        m.command("set_priority", {"chat_id": "group", "level": "admin", "request_id": rid})


def test_all_write_operations_share_duplicate_protection(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "IDEMPOTENCY_DB", tmp_path / "state" / "ops.sqlite3")
    monkeypatch.setattr(m, "_cli_path", lambda: "/fixed/beeper")
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return type("R", (), {"returncode": 0, "stdout": b'{"success":true,"data":{"messageID":"m-1"}}', "stderr": b""})()

    monkeypatch.setattr(m.subprocess, "run", run)
    rid = str(uuid.uuid4())
    args = {"chat_id": "group", "message_id": "m-0", "reaction": "👍", "request_id": rid}
    first = m.execute("send_reaction", args)
    second = m.execute("send_reaction", args)
    assert first["status"] == "sent" and first["message_id"] == "m-1"
    assert second["duplicate_request"] is True and len(calls) == 1


def test_rejects_non_mxc_attachment_and_invalid_idempotency():
    with pytest.raises(m.RequestError):
        m.command("download_attachment", {"url": "https://example.org/file"})
    with pytest.raises(m.RequestError):
        m.command("send_message", {"chat_id": "c", "text": "x", "request_id": "not-a-uuid"})


def test_executor_emits_only_sanitized_errors(monkeypatch, capsys):
    monkeypatch.setattr(m, "_cli_path", lambda: "/fixed/beeper")
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: type("R", (), {
        "returncode": 1, "stdout": b"", "stderr": b"401 token=private"})())
    with pytest.raises(m.RequestError) as error:
        m._run(["accounts", "list"])
    assert error.value.code == "unauthorized"
    assert "private" not in capsys.readouterr().out


def test_idempotency_record_does_not_store_message_body(monkeypatch, tmp_path):
    monkeypatch.setattr(m, "IDEMPOTENCY_DB", tmp_path / "state" / "ops.sqlite3")
    request_id = str(uuid.uuid4())
    args = {"chat_id": "c", "text": "private message body", "request_id": request_id}
    cached, prior, db = m._begin_idempotent("send_message", args)
    assert not cached and prior is None and db is not None
    m._finish_idempotent(db, request_id, "completed", {"status": "sent", "message_id": "m1"})
    raw = m.IDEMPOTENCY_DB.read_bytes()
    assert b"private message body" not in raw
    cached, prior, db = m._begin_idempotent("send_message", args)
    assert cached and prior == {"status": "sent", "message_id": "m1"} and db is None
    args["text"] = "different body"
    with pytest.raises(m.RequestError, match="different content"):
        m._begin_idempotent("send_message", args)


def test_desktop_rest_adapter_avoids_slow_chats_search_and_maps_errors(monkeypatch, tmp_path):
    target_dir = tmp_path / ".beeper" / "targets"
    target_dir.mkdir(parents=True)
    (target_dir / f"{m.TARGET}.json").write_text(
        json.dumps({"baseURL": "http://127.0.0.1:23374", "auth": {"accessToken": "tok-synth"}})
    )
    monkeypatch.setenv("HOME", str(tmp_path))

    requested_paths = []

    class FakeResp:
        def __init__(self, payload, status=200):
            self.status = status
            self._raw = json.dumps(payload).encode() if isinstance(payload, (dict, list)) else b""

        def read(self, _n=-1):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=15):
        url = req.full_url
        requested_paths.append(url)
        if url.endswith("/health"):
            return FakeResp(b"")
        if url.endswith("/v1/accounts"):
            return FakeResp([{"accountID": "whatsapp.123", "network": "WhatsApp"}])
        if "/v1/chats?" in url:
            return FakeResp({
                "items": [
                    {
                        "id": "!chat-1:beeper.local",
                        "title": "Compiler Study Group",
                        "participants": {"items": [{"fullName": "Alice"}]},
                    }
                ],
                "hasMore": False,
                "oldestCursor": "c1",
                "newestCursor": "c2",
            })
        if "/v1/chats/%21chat-1%3Abeeper.local/messages" in url:
            return FakeResp({
                "items": [{"id": "m2", "sortKey": "200"}, {"id": "m1", "sortKey": "100"}],
                "hasMore": True,
                "oldestCursor": "100",
                "newestCursor": "200",
            })
        if "/v1/messages/search" in url:
            return FakeResp({"items": [{"id": "m9"}], "hasMore": False})
        raise AssertionError(f"Unexpected REST path {url}")

    monkeypatch.setattr(m.urllib.request, "urlopen", fake_urlopen)

    probe = m.execute("health_probe", {})
    assert probe["status"] == "connected_operational" and probe["account_count"] == 1

    chats = m.execute("search_chats", {"query": "compiler", "limit": 5})
    assert len(chats["result"]["data"]) == 1
    assert not any("/v1/chats/search" in p for p in requested_paths)

    msgs = m.execute("list_messages", {"chat_id": "!chat-1:beeper.local", "limit": 2, "before_cursor": "250"})
    assert msgs["oldest_cursor"] == "100" and msgs["newest_cursor"] == "200"

    search_res = m.execute("search_messages", {"query": "exam", "account": "whatsapp", "limit": 5})
    assert len(search_res["result"]["data"]) == 1
    assert any("accountIDs=whatsapp.123" in p for p in requested_paths)

    import urllib.error
    monkeypatch.setattr(
        m.urllib.request,
        "urlopen",
        lambda req, timeout=15: (_ for _ in ()).throw(urllib.error.HTTPError(req.full_url, 429, "Too Many", {}, None)),
    )
    with pytest.raises(m.RequestError) as err:
        m.execute("get_accounts", {})
    assert err.value.code == "rate_limited"


def test_filtered_list_chats_uses_requested_page_size_and_exposes_partial_cursor(monkeypatch):
    calls = []

    def fetch(base_url, token, path, *, timeout):
        calls.append((path, timeout))
        return {
            "items": [
                {"id": "low-1", "isLowPriority": True},
                {"id": "main-1", "isLowPriority": False},
            ],
            "hasMore": True,
            "oldestCursor": "cursor-page-1",
            "newestCursor": "cursor-newest",
        }

    monkeypatch.setattr(m, "_desktop_http_get", fetch)
    result = m._execute_desktop_api(
        "list_chats",
        {"limit": 2, "low_priority": False},
        "http://localhost",
        "test",
    )
    assert "limit=2" in calls[0][0]
    assert len(result["result"]["data"]) == 1
    assert result["result"]["data"][0]["id"] == "main-1"
    assert result["has_more"] is True
    assert result["oldest_cursor"] == "cursor-page-1"
    assert result["partial"] is True
    assert result["partial_reason"] == "filtered_page"


def test_rest_search_scopes_chat_scan_to_requested_account(monkeypatch):
    calls = []

    def resolve(_base_url, _token, account):
        assert account == "matrix"
        return ["matrix.owner"]

    def fetch(base_url, token, path, *, timeout):
        calls.append((path, timeout))
        return {
            "items": [
                {"id": "self", "accountID": "matrix.owner", "title": "Note to self"},
            ],
            "hasMore": False,
            "oldestCursor": "old",
            "newestCursor": "new",
        }

    monkeypatch.setattr(m, "_resolve_account_ids", resolve)
    monkeypatch.setattr(m, "_desktop_http_get", fetch)
    result = m._execute_desktop_api(
        "search_chats",
        {"query": "Note to self", "limit": 5, "account": "matrix"},
        "http://localhost",
        "test",
    )
    assert len(result["result"]["data"]) == 1
    assert "accountIDs=matrix.owner" in calls[0][0]


def test_list_chats_and_messages_support_cursor_and_direction(monkeypatch):
    import integrations.beeper.cli_executor as m

    seen = []

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def read(self, n=-1):
            return json.dumps(self._payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(m, "_desktop_target_config", lambda: ("http://127.0.0.1:23374", "desktop-tok"))
    monkeypatch.setattr(
        m.urllib.request,
        "urlopen",
        lambda req, timeout=15: (
            seen.append(req.full_url)
            or FakeResp(
                {
                    "items": [{"id": "item-2", "sortKey": "99"}],
                    "hasMore": False,
                    "oldestCursor": "99",
                    "newestCursor": "99",
                }
            )
        ),
    )

    chat_page = m.execute("list_chats", {"limit": 2, "cursor": "cur-a", "direction": "before"})
    assert chat_page["oldest_cursor"] == "99" and chat_page["has_more"] is False
    assert any("/v1/chats?" in u and "direction=before" in u and "cursor=cur-a" in u for u in seen)

    msg_page = m.execute(
        "list_messages",
        {"chat_id": "!c:beeper.local", "limit": 5, "cursor": "cur-b", "direction": "after"},
    )
    assert msg_page["has_more"] is False and msg_page["returned_count"] == 1
    assert any("messages?" in u and "direction=after" in u and "cursor=cur-b" in u for u in seen)

    # CLI fallback command preserves cursor flags too
    assert "--before-cursor=cur-a" in m.command("list_chats", {"limit": 2, "cursor": "cur-a", "direction": "before"})
    assert "--after-cursor=cur-b" in m.command("list_messages", {"chat_id": "!c", "cursor": "cur-b", "direction": "after"})

    with pytest.raises(m.RequestError):
        m.command("list_messages", {"chat_id": "!c", "cursor": "cur", "direction": "sideways"})
    with pytest.raises(m.RequestError):
        m.command("list_messages", {"chat_id": "!c", "cursor": "cur", "before_cursor": "b"})


def test_rest_search_deduplicates_results_and_reports_repeated_cursor(monkeypatch):
    calls = []

    def fetch(base_url, token, path, *, timeout):
        calls.append((path, timeout))
        return {
            "items": [{"id": "a", "title": "Compiler Study"}],
            "hasMore": True,
            "oldestCursor": "repeat",
        }

    monkeypatch.setattr(m, "_desktop_http_get", fetch)
    found = m._execute_desktop_api("search_chats", {"query": "compiler"}, "http://localhost", "test")
    assert [row["id"] for row in found["result"]["data"]] == ["a"]
    assert found["partial"] is True
    assert found["partial_reason"] == "invalid_or_repeated_cursor"
    assert len(calls) == 2 and "cursor=repeat" in calls[1][0]
    assert 0 < calls[1][1] <= calls[0][1] <= 4.5


def test_attachment_cap_includes_base64_expansion(monkeypatch):
    monkeypatch.setattr(m, "MAX_RESULT", 256)
    monkeypatch.setattr(m, "_run", lambda *args, **kwargs: b"x" * 100)
    with pytest.raises(m.RequestError) as exc:
        m.execute("download_attachment", {"url": "mxc://beeper/media-1"})
    assert exc.value.code == "result_too_large"


def test_stage_chat_export_uses_full_cli_output_and_owner_scoped_chunks(monkeypatch, tmp_path):
    import hashlib
    import json
    from integrations.beeper import cli_executor as m

    argv = m.command("stage_chat_export", {
        "chat_id": "!chat:beeper.local", "limit": 500, "owner_client_id": "client-a",
    })
    assert argv[:2] == ["messages", "export"]
    assert "--chat=!chat:beeper.local" in argv
    assert "--limit=500" in argv
    assert "--output=-" in argv
    assert "--full" in argv and "--read-only" in argv

    monkeypatch.setattr(m, "IDEMPOTENCY_DB", tmp_path / "state" / "ops.sqlite3")
    monkeypatch.setattr(m, "ARTIFACT_DIR", tmp_path / "artifacts")
    payload = json.dumps({"chat_id": "!chat:beeper.local", "messages": [{"id": "m1"}]}).encode()
    calls = []
    monkeypatch.setattr(m, "_run", lambda command, timeout=60, binary=False: calls.append((command, timeout, binary)) or payload)

    staged = m.execute("stage_chat_export", {
        "chat_id": "!chat:beeper.local", "limit": 500, "owner_client_id": "client-a",
    })
    assert calls and calls[0][2] is True
    assert staged["direction"] == "download"
    assert staged["filename"].endswith(".json")
    assert staged["sha256"] == hashlib.sha256(payload).hexdigest()
    chunk = m.execute("read_artifact_chunk", {
        "artifact_id": staged["artifact_id"], "chunk_index": 0, "owner_client_id": "client-a",
    })
    assert base64.b64decode(chunk["content_base64"]) == payload
    assert chunk["file_sha256"] == staged["sha256"]
    with pytest.raises(m.RequestError) as err:
        m.execute("read_artifact_chunk", {
            "artifact_id": staged["artifact_id"], "chunk_index": 0, "owner_client_id": "client-b",
        })
    assert err.value.code == "forbidden"
    cleaned = m.execute("cleanup_artifact", {
        "artifact_id": staged["artifact_id"], "owner_client_id": "client-a",
    })
    assert cleaned["status"] == "deleted"


def test_stage_chat_export_rejects_unbounded_limits_and_extra_flags():
    from integrations.beeper import cli_executor as m
    with pytest.raises(m.RequestError):
        m.command("stage_chat_export", {"chat_id": "chat", "limit": 10001})
    with pytest.raises(m.RequestError):
        m.command("stage_chat_export", {"chat_id": "chat", "limit": 100, "out": "/tmp/unsafe"})


def test_send_message_reads_back_message_and_delivery_status_without_retry(monkeypatch, tmp_path):
    import json
    from integrations.beeper import cli_executor as m

    monkeypatch.setattr(m, "IDEMPOTENCY_DB", tmp_path / "state" / "ops.sqlite3")
    monkeypatch.setattr(m, "_cli_path", lambda: "/fixed/beeper")
    cli_calls = []
    monkeypatch.setattr(m, "_run", lambda argv, timeout=60, **kwargs: cli_calls.append(argv) or json.dumps({"messageID": "m-123"}).encode())
    monkeypatch.setattr(m, "_desktop_target_config", lambda: ("http://127.0.0.1:23374", "token"))
    read_calls = []
    monkeypatch.setattr(m, "_execute_desktop_api", lambda tool, args, *target: read_calls.append((tool, args)) or {
        "tool": "get_message",
        "result": {"id": "m-123", "sendStatus": {"status": "SUCCESS", "deliveredToUsers": ["@recipient:beeper.local"]}},
    })
    result = m.execute("send_message", {
        "chat_id": "!chat:beeper.local", "text": "authorized test", "request_id": str(uuid.uuid4()),
    })
    assert result["status"] == "sent" and result["verified"] is True
    assert result["delivery_status"] == "SUCCESS"
    assert result["delivered_to_users"] == ["@recipient:beeper.local"]
    assert len(cli_calls) == 1
    assert read_calls == [("get_message", {"chat_id": "!chat:beeper.local", "message_id": "m-123"})]
