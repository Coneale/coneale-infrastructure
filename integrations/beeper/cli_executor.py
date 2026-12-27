#!/usr/bin/env python3
"""Forced-command, structured Beeper CLI executor for the existing server profile.

This process is started by a dedicated SSH key whose authorized_keys entry
forces this program. It accepts a single JSON request; it never invokes a shell
or reads caller-selected paths. Authentication remains the CLI's existing
owner-authorized target session.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any

TARGET = "coneale-tasks"
MAX_REQUEST = 10 * 1024 * 1024
MAX_RESULT = 9 * 1024 * 1024
MAX_FILE = 6 * 1024 * 1024
# Authenticated read calls against the headless server can be slow. Keep one
# explicit upper bound for all reads while leaving writes on their existing
# wait/idempotency window.
READ_TIMEOUT_SECONDS = 75
READ_TOOLS = frozenset({
    "get_accounts", "show_account", "list_chats", "get_chat", "search_chats",
    "list_messages", "search_messages", "get_message", "message_context",
    "list_contacts", "search_contacts", "get_contact", "download_attachment",
})
# Ordinary conversation operations are available to clients explicitly granted
# beeper:write. Account/profile/authentication changes and destructive deletion
# remain outside this surface.
WRITE_TOOLS = frozenset({
    "start_chat", "send_message", "upload_file", "send_reaction", "edit_message",
    "archive_chat", "unarchive_chat", "pin_chat", "unpin_chat", "mute_chat",
    "unmute_chat", "mark_read", "mark_unread", "set_priority",
})
IDEMPOTENCY_DB = Path.home() / ".local/state/coneale/beeper-cli-operations.sqlite3"


class RequestError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _string(value: Any, name: str, *, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise RequestError("invalid_argument", f"Invalid {name}")
    return value


def _limit(value: Any, default: int = 20) -> int:
    if value is None:
        return default
    if type(value) is not int or not 1 <= value <= 100:
        raise RequestError("invalid_argument", "limit must be an integer between 1 and 100")
    return value


def _cli_path() -> str:
    explicit = os.environ.get("BEEPER_CLI_PATH")
    if explicit:
        path = Path(explicit)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise RequestError("unavailable", "Installed Beeper CLI was not found")
    preferred = Path.home() / ".local/bin/beeper"
    if preferred.is_file() and os.access(preferred, os.X_OK):
        return str(preferred)
    matches = sorted((Path.home() / ".local/share").glob("beeper-cli-*/bin/beeper"))
    matches = [p for p in matches if p.is_file() and os.access(p, os.X_OK)]
    if len(matches) != 1:
        raise RequestError("unavailable", "Expected one installed Beeper CLI")
    return str(matches[0])


def command(tool: str, args: dict[str, Any]) -> list[str]:
    """Map public tool names to fixed CLI argv; no caller-supplied flags."""
    if not isinstance(args, dict):
        raise RequestError("invalid_argument", "arguments must be an object")
    readonly = tool in READ_TOOLS
    if not readonly and tool not in WRITE_TOOLS:
        raise RequestError("forbidden", "Beeper command is not allowlisted")
    # In the installed CLI v0.6.4 global options are parsed after the command
    # path (the command manifest examples use `accounts list --json`).
    cli_timeout = READ_TIMEOUT_SECONDS if readonly else 55
    common = ["--target=" + TARGET, "--json", "--quiet", f"--timeout={cli_timeout}s"]
    if readonly:
        common.append("--read-only")
    if tool == "get_accounts":
        _only(args, set())
        return ["accounts", "list", *common]
    if tool == "show_account":
        _only(args, {"account"})
        return ["accounts", "show", _string(args.get("account"), "account", maximum=256), *common]
    if tool == "list_chats":
        _only(args, {"limit", "account", "archived", "pinned", "muted", "unread", "low_priority"})
        out = ["chats", "list", "--limit=" + str(_limit(args.get("limit"))), *common]
        if args.get("account") is not None:
            out.append("--account=" + _string(args["account"], "account", maximum=256))
        for key, flag in (("archived", "--archived"), ("pinned", "--pinned"),
                          ("muted", "--muted"), ("unread", "--unread"),
                          ("low_priority", "--low-priority")):
            if args.get(key) is True:
                out.append(flag)
            elif args.get(key) is False:
                out.append("--no-" + flag[2:])
        return out
    if tool == "get_chat":
        _only(args, {"chat_id"})
        return ["chats", "show", "--chat=" + _string(args.get("chat_id"), "chat_id"), *common]
    if tool == "search_chats":
        _only(args, {"query", "limit"})
        return ["chats", "search", *common, "--limit=" + str(_limit(args.get("limit"))),
                "--", _string(args.get("query"), "query", maximum=300)]
    if tool == "list_messages":
        _only(args, {"chat_id", "limit", "before_cursor", "after_cursor"})
        out = ["messages", "list", "--chat=" + _string(args.get("chat_id"), "chat_id"),
               "--limit=" + str(_limit(args.get("limit"))), *common]
        if args.get("before_cursor") is not None:
            out.append("--before-cursor=" + _string(args["before_cursor"], "before_cursor"))
        if args.get("after_cursor") is not None:
            out.append("--after-cursor=" + _string(args["after_cursor"], "after_cursor"))
        return out
    if tool == "search_messages":
        _only(args, {"query", "limit", "chat_id", "account", "after", "before"})
        out = ["messages", "search", *common, "--limit=" + str(_limit(args.get("limit")))]
        for key, flag, maximum in (("chat_id", "--chat=", 512), ("account", "--account=", 256),
                                   ("after", "--after=", 40), ("before", "--before=", 40)):
            if args.get(key) is not None:
                out.append(flag + _string(args[key], key, maximum=maximum))
        if args.get("query") is not None:
            out.extend(["--", _string(args["query"], "query", maximum=300)])
        return out
    if tool == "search_contacts":
        _only(args, {"query", "limit"})
        return ["contacts", "search", *common, "--limit=" + str(_limit(args.get("limit"))),
                "--", _string(args.get("query"), "query", maximum=300)]
    if tool == "list_contacts":
        _only(args, {"limit", "account", "query"})
        out = ["contacts", "list", "--limit=" + str(_limit(args.get("limit"))), *common]
        if args.get("account") is not None:
            out.append("--account=" + _string(args["account"], "account", maximum=256))
        if args.get("query") is not None:
            out.extend(["--", _string(args["query"], "query", maximum=300)])
        return out
    if tool == "get_contact":
        _only(args, {"contact_id", "account"})
        out = ["contacts", "show", _string(args.get("contact_id"), "contact_id", maximum=512), *common]
        if args.get("account") is not None:
            out.append("--account=" + _string(args["account"], "account", maximum=256))
        return out
    if tool == "get_message":
        _only(args, {"chat_id", "message_id"})
        return ["messages", "show", "--chat=" + _string(args.get("chat_id"), "chat_id"),
                "--id=" + _string(args.get("message_id"), "message_id"), *common]
    if tool == "message_context":
        _only(args, {"chat_id", "message_id", "before", "after"})
        before, after = _limit(args.get("before"), 10), _limit(args.get("after"), 10)
        return ["messages", "context", "--chat=" + _string(args.get("chat_id"), "chat_id"),
                "--id=" + _string(args.get("message_id"), "message_id"),
                "--before=" + str(before), "--after=" + str(after), *common]
    if tool == "download_attachment":
        _only(args, {"url"})
        url = _string(args.get("url"), "attachment URL", maximum=2048)
        if not url.startswith(("mxc://", "localmxc://")):
            raise RequestError("invalid_argument", "Only Beeper media URLs are accepted")
        # The media command streams bytes to stdout; see run() for binary handling.
        return ["media", "download", url, "--out", "-", "--target=" + TARGET,
                "--quiet", "--read-only", f"--timeout={READ_TIMEOUT_SECONDS}s"]
    if tool == "send_message":
        _only(args, {"chat_id", "text", "reply_to", "request_id"})
        _require_request_id(args)
        if not isinstance(args.get("text"), str) or not args["text"].strip() or len(args["text"]) > 8000 or "\x00" in args["text"]:
            raise RequestError("invalid_argument", "Message text must be 1–8000 characters")
        out = ["send", "text", "--to=" + _string(args.get("chat_id"), "chat_id"),
               "--message=" + args["text"], "--wait", "--wait-timeout=45000", *common]
        if args.get("reply_to") is not None:
            out.append("--reply-to=" + _string(args["reply_to"], "reply_to"))
        return out
    if tool == "start_chat":
        _only(args, {"user", "account", "title", "request_id"})
        _require_request_id(args)
        out = ["chats", "start", _string(args.get("user"), "user", maximum=512), *common]
        if args.get("account") is not None:
            out.append("--account=" + _string(args["account"], "account", maximum=256))
        if args.get("title") is not None:
            out.append("--title=" + _string(args["title"], "title", maximum=180))
        return out
    if tool == "send_reaction":
        _only(args, {"chat_id", "message_id", "reaction", "request_id"})
        _require_request_id(args)
        return ["send", "react", "--to=" + _string(args.get("chat_id"), "chat_id"),
                "--id=" + _string(args.get("message_id"), "message_id"),
                "--reaction=" + _string(args.get("reaction"), "reaction", maximum=128),
                *common]
    if tool == "edit_message":
        _only(args, {"chat_id", "message_id", "text", "request_id"})
        _require_request_id(args)
        text = args.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 8000 or "\x00" in text:
            raise RequestError("invalid_argument", "Edited message text must be 1–8000 characters")
        return ["messages", "edit", "--chat=" + _string(args.get("chat_id"), "chat_id"),
                "--id=" + _string(args.get("message_id"), "message_id"), "--message=" + text, *common]
    if tool in {"archive_chat", "unarchive_chat", "pin_chat", "unpin_chat", "mute_chat",
                "unmute_chat", "mark_read", "mark_unread"}:
        _only(args, {"chat_id", "request_id"})
        _require_request_id(args)
        command_name = {
            "archive_chat": ("chats", "archive"), "unarchive_chat": ("chats", "unarchive"),
            "pin_chat": ("chats", "pin"), "unpin_chat": ("chats", "unpin"),
            "mute_chat": ("chats", "mute"), "unmute_chat": ("chats", "unmute"),
            "mark_read": ("chats", "mark-read"), "mark_unread": ("chats", "mark-unread"),
        }[tool]
        return [*command_name, "--chat=" + _string(args.get("chat_id"), "chat_id"), *common]
    if tool == "set_priority":
        _only(args, {"chat_id", "level", "request_id"})
        _require_request_id(args)
        level = args.get("level")
        if level not in {"inbox", "low"}:
            raise RequestError("invalid_argument", "level must be inbox or low")
        return ["chats", "priority", "--chat=" + _string(args.get("chat_id"), "chat_id"),
                "--level=" + level, *common]
    if tool == "upload_file":
        _only(args, {"chat_id", "filename", "content_base64", "mime_type", "caption", "request_id"})
        _require_request_id(args)
        name = Path(_string(args.get("filename"), "filename", maximum=180)).name
        if name in {"", ".", ".."}:
            raise RequestError("invalid_argument", "Invalid filename")
        encoded = _string(args.get("content_base64"), "content_base64", maximum=9 * 1024 * 1024)
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise RequestError("invalid_argument", "File content must be valid base64") from None
        if not content or len(content) > MAX_FILE:
            raise RequestError("invalid_argument", "File must be between 1 byte and 6 MiB")
        # A private temporary file is added by execute(); callers cannot choose
        # a path on the Beeper VM.
        out = ["send", "file", "--to=" + _string(args.get("chat_id"), "chat_id"),
               "--file=__CONEALE_PRIVATE_UPLOAD__", "--filename=" + name,
               "--wait", "--wait-timeout=45000", *common]
        if args.get("caption") is not None:
            out.append("--caption=" + _string(args["caption"], "caption", maximum=2000))
        return out
    raise RequestError("forbidden", "Beeper command is not allowlisted")


def _only(args: dict[str, Any], allowed: set[str]) -> None:
    extra = set(args) - allowed
    if extra:
        raise RequestError("invalid_argument", "Unexpected arguments: " + ", ".join(sorted(extra)))


def _uuid(value: str) -> None:
    try:
        uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise RequestError("invalid_argument", "request_id must be a UUID") from None


def _require_request_id(args: dict[str, Any]) -> str:
    value = _string(args.get("request_id"), "request_id", maximum=36)
    _uuid(value)
    return value


def _request_hash(tool: str, args: dict[str, Any]) -> str:
    stable = {k: v for k, v in args.items() if k != "request_id"}
    data = json.dumps({"tool": tool, "arguments": stable}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _begin_idempotent(tool: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any] | None, sqlite3.Connection | None]:
    request_id = args.get("request_id")
    if not request_id:
        return False, None, None
    _uuid(request_id)
    path = IDEMPOTENCY_DB
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    db = sqlite3.connect(path, timeout=8, isolation_level=None)
    os.chmod(path, 0o600)
    db.execute("PRAGMA busy_timeout=8000")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS operations (request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, state TEXT NOT NULL, result_json TEXT, created_at INTEGER NOT NULL)")
    digest = _request_hash(tool, args)
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT request_hash,state,result_json FROM operations WHERE request_id=?", (request_id,)).fetchone()
    if row:
        db.execute("COMMIT")
        db.close()
        if row[0] != digest:
            raise RequestError("idempotency_conflict", "request_id was already used for different content")
        if row[1] == "completed" and row[2]:
            return True, json.loads(row[2]), None
        raise RequestError("operation_uncertain", "This send was already started; inspect chat history before retrying")
    db.execute("INSERT INTO operations(request_id,request_hash,state,created_at) VALUES(?,?,?,?)",
               (request_id, digest, "pending", int(time.time())))
    db.execute("COMMIT")
    return False, None, db


def _finish_idempotent(db: sqlite3.Connection | None, request_id: str | None,
                       state: str, result: dict[str, Any] | None = None) -> None:
    if db is None:
        return
    try:
        db.execute("UPDATE operations SET state=?,result_json=? WHERE request_id=?",
                   (state, json.dumps(result, separators=(",", ":")) if result else None, request_id))
    finally:
        db.close()


def _cli_environment() -> dict[str, str]:
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}


def _parse_json_result(stdout: bytes) -> dict[str, Any]:
    if len(stdout) > MAX_RESULT:
        raise RequestError("result_too_large", "Beeper returned too much data; narrow the request")
    try:
        payload = json.loads(stdout)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RequestError("invalid_cli_response", "Beeper CLI returned an invalid JSON response") from None
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise RequestError("beeper_operation_failed", "Beeper rejected the requested operation")
    return payload.get("data") if isinstance(payload.get("data"), dict) else {"data": payload.get("data")}


def _run(argv: list[str], timeout: int = 60, *, binary: bool = False) -> bytes:
    try:
        result = subprocess.run([_cli_path(), *argv], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=timeout, check=False, env=_cli_environment())
    except subprocess.TimeoutExpired:
        raise RequestError("timeout", "Beeper did not finish before the operation timeout") from None
    except OSError:
        raise RequestError("cli_unavailable", "The installed Beeper CLI could not be started") from None
    if result.returncode:
        if result.returncode < 0 or result.returncode in {130, 143}:
            raise RequestError("cancelled", "Beeper command interrupted")
        diagnostic = (result.stderr or b"").lower()
        code = "unauthorized" if b"401" in diagnostic or b"unauthorized" in diagnostic else (
            "forbidden" if b"403" in diagnostic or b"forbidden" in diagnostic else "beeper_operation_failed")
        if code == "beeper_operation_failed" and (result.returncode == 124 or b"deadline exceeded" in diagnostic or b"timed out" in diagnostic):
            code = "timeout"
        raise RequestError(code, "Beeper CLI operation failed; check target authorization and service health")
    if binary:
        if len(result.stdout) > MAX_RESULT:
            raise RequestError("result_too_large", "Attachment exceeds the transfer limit")
        return result.stdout
    return json.dumps(_parse_json_result(result.stdout), ensure_ascii=False, separators=(",", ":")).encode()


def _search(tool: str, args: dict[str, Any], argv: list[str]) -> dict[str, Any]:
    kind = argv[0]
    query = " ".join(args["query"].casefold().split())
    limit = _limit(args.get("limit"))
    deadline = time.monotonic() + 24
    matches = {}
    seen = set()
    reason = None
    source = "search"
    cursor = None
    cursor_flag = None

    def fetch(cmd, seconds):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RequestError("timeout", "Search budget exhausted")
        cmd[cmd.index(f"--timeout={READ_TIMEOUT_SECONDS}s")] = f"--timeout={seconds}s"
        return json.loads(_run(cmd, timeout=min(seconds + 1, remaining)))

    for page in range(5):
        try:
            if page == 0:
                payload = fetch(argv, 5)
            else:
                options = {"limit": 100}
                if kind == "contacts":
                    options["query"] = args["query"]
                cmd = command("list_" + kind, options)
                if cursor:
                    if not cursor_flag:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            reason = "timeout"
                            break
                        help_text = _run([kind, "list", "--help"], timeout=min(2, remaining), binary=True)
                        if not re.search(rb"(?<!\S)--cursor(?:[ =\n]|$)", help_text):
                            reason = "pagination_unavailable"
                            break
                        cursor_flag = "--cursor="
                    cmd.insert(cmd.index("--") if "--" in cmd else len(cmd),
                               cursor_flag + _string(cursor, "cursor"))
                payload = fetch(cmd, 4)
        except RequestError as exc:
            if exc.code not in {"timeout", "beeper_operation_failed", "result_too_large"}:
                raise
            if page == 0:
                source = "list"
                continue
            if not matches:
                raise
            reason = exc.code
            break

        rows = payload.get("data", payload.get(kind, payload.get("items")))
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise RequestError("invalid_cli_response", "Expected a Beeper result list")
        for row in rows:
            fields = ("title", "name", "displayName", "username", "phoneNumber", "email",
                      "id", "chatID", "userID", "contactID")
            labels = {" ".join(v.casefold().split()) for k in fields
                      if isinstance(v := row.get(k), str)}
            if page and not any(query in label for label in labels):
                continue
            identity = row.get("id") or row.get("chatID" if kind == "chats" else "userID") or row.get("contactID")
            key = (str(row.get("accountID", "")), str(identity) if identity else json.dumps(row, sort_keys=True))
            exact = query in labels
            if key not in matches or exact:
                matches[key] = (exact, row)
        if not page and not rows:
            source = "list"
            continue
        cursor = payload.get("nextCursor") or payload.get("next_cursor")
        if not page:
            if cursor or len(rows) >= limit or payload.get("hasMore"):
                reason = "search_limit"
            break
        if not cursor:
            if payload.get("hasMore", len(rows) >= 100):
                reason = "pagination_unavailable"
            break
        if not isinstance(cursor, str) or cursor in seen:
            reason = "invalid_or_repeated_cursor"
            break
        seen.add(cursor)
    else:
        reason = "page_limit"

    ordered = sorted(matches.values(), key=lambda pair: not pair[0])
    exact_count = sum(exact for exact, _ in ordered)
    if len(ordered) > limit:
        reason = reason or "result_limit"
    return {"tool": tool, "result": {"data": [row for _, row in ordered[:limit]]},
            "source": source, "partial": bool(reason), "partial_reason": reason,
            "exact_count": exact_count, "match_count": len(ordered),
            "ambiguous": len(ordered) > 1}


def execute(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise RequestError("invalid_argument", "arguments must be an object")
    argv = command(tool, args)
    if tool in {"search_chats", "search_contacts"}:
        return _search(tool, args, argv)
    read_timeout = READ_TIMEOUT_SECONDS + 5 if tool in READ_TOOLS else 60
    if tool == "download_attachment":
        raw = _run(argv, timeout=read_timeout, binary=True)
        # Base64 expands every three bytes to four, before the JSON envelope.
        if 4 * ((len(raw) + 2) // 3) + 128 > MAX_RESULT:
            raise RequestError("result_too_large", "Encoded attachment exceeds the 9 MiB result limit")
        return {"mime_type": "application/octet-stream", "byte_length": len(raw),
                "content_base64": base64.b64encode(raw).decode("ascii")}
    if tool in WRITE_TOOLS:
        request_id = _require_request_id(args)
        cached, prior, db = _begin_idempotent(tool, args)
        if cached:
            return {**prior, "duplicate_request": True}
        upload_path = None
        try:
            if tool == "upload_file":
                content = base64.b64decode(args["content_base64"], validate=True)
                fd, upload_path = tempfile.mkstemp(prefix="coneale-beeper-upload-")
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                argv = _command_for_upload(argv, upload_path)
            data = json.loads(_run(argv, timeout=60))
            result = {"accepted": True, "tool": tool,
                      "status": "sent" if tool in {"send_message", "upload_file", "send_reaction"} else "completed"}
            chat_id = args.get("chat_id")
            if isinstance(chat_id, str):
                result["chat_id"] = chat_id
            message_id = data.get("messageID") or data.get("id")
            if isinstance(message_id, (str, int)):
                result["message_id"] = str(message_id)
            chat = data.get("chat") or data.get("chatID")
            if isinstance(chat, (str, int)) and tool == "start_chat":
                result["chat_id"] = str(chat)
            if tool == "upload_file":
                result["filename"] = Path(args["filename"]).name
            _finish_idempotent(db, request_id, "completed", result)
            return result
        except BaseException:
            _finish_idempotent(db, request_id, "uncertain")
            raise
        finally:
            if upload_path:
                try:
                    os.unlink(upload_path)
                except FileNotFoundError:
                    pass
    data = json.loads(_run(argv, timeout=read_timeout))
    result = {"tool": tool, "result": data}
    if tool == "list_messages":
        # Beeper CLI v0.6.4 strips the Desktop API's page envelope. Its messages
        # still carry sortKey, which is the actual API cursor. The CLI flags are
        # documented as message IDs, but upstream currently forwards them as
        # cursors; returning these exact sort keys lets clients page correctly.
        page = data.get("data") if isinstance(data, dict) else None
        # The CLI JSON transport may wrap the message array in its own `data`
        # object. Accept both response shapes, while leaving the original result
        # untouched for clients that need the provider's complete envelope.
        if isinstance(page, dict):
            page = page.get("data")
        if isinstance(page, list) and page:
            newest = page[0].get("sortKey") if isinstance(page[0], dict) else None
            oldest = page[-1].get("sortKey") if isinstance(page[-1], dict) else None
            if isinstance(newest, str) and isinstance(oldest, str):
                result["newest_cursor"] = newest
                result["oldest_cursor"] = oldest
                result["returned_count"] = len(page)
                result["requested_limit"] = _limit(args.get("limit"))
    return result


def _command_for_upload(argv: list[str], path: str) -> list[str]:
    # Replace the absent file argument; _run() adds the CLI executable itself.
    marker = "--file=__CONEALE_PRIVATE_UPLOAD__"
    if argv.count(marker) != 1:
        raise RequestError("invalid_argument", "Upload command could not be constructed")
    return ["--file=" + path if item == marker else item for item in argv]


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(raw) > MAX_REQUEST:
            raise RequestError("request_too_large", "Beeper request exceeds the input limit")
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"tool", "arguments"}:
            raise RequestError("invalid_request", "Expected tool and arguments fields")
        output = {"ok": True, "result": execute(request["tool"], request["arguments"])}
    except RequestError as exc:
        output = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except Exception:
        output = {"ok": False, "error": {"code": "internal_error", "message": "Beeper command failed safely"}}
    encoded = json.dumps(output, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > MAX_RESULT:
        encoded = b'{"ok":false,"error":{"code":"result_too_large","message":"Beeper result exceeds transfer limit"}}'
    sys.stdout.buffer.write(encoded + b"\n")
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
