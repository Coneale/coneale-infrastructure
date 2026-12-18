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
import urllib.error
import urllib.parse
import urllib.request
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
HEALTH_PROBE_TIMEOUT_SECONDS = 8
MAX_SEARCH_CHAT_PAGES = 3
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
        _only(args, {"limit", "account", "archived", "pinned", "muted", "unread", "low_priority",
                     "cursor", "direction", "before_cursor", "after_cursor"})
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
        c_dir, c_val = _resolve_cursor_args(args)
        if c_val is not None:
            out.append(("--before-cursor=" if c_dir == "before" else "--after-cursor=") + c_val)
        return out
    if tool == "get_chat":
        _only(args, {"chat_id"})
        return ["chats", "show", "--chat=" + _string(args.get("chat_id"), "chat_id"), *common]
    if tool == "search_chats":
        _only(args, {"query", "limit"})
        return ["chats", "search", *common, "--limit=" + str(_limit(args.get("limit"))),
                "--", _string(args.get("query"), "query", maximum=300)]
    if tool == "list_messages":
        _only(args, {"chat_id", "limit", "before_cursor", "after_cursor", "cursor", "direction"})
        out = ["messages", "list", "--chat=" + _string(args.get("chat_id"), "chat_id"),
               "--limit=" + str(_limit(args.get("limit"))), *common]
        c_dir, c_val = _resolve_cursor_args(args)
        if c_val is not None:
            out.append(("--before-cursor=" if c_dir == "before" else "--after-cursor=") + c_val)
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


_REST_READ_TOOLS = frozenset({
    "get_accounts", "show_account", "list_chats", "get_chat",
    "search_chats", "list_messages", "search_messages",
    "get_message", "message_context",
})


def _desktop_target_config() -> tuple[str, str] | None:
    """Return (base_url, bearer_token) for the configured Beeper target when present."""
    path = Path.home() / ".beeper" / "targets" / f"{TARGET}.json"
    try:
        if not path.is_file() or path.is_symlink():
            return None
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(cfg, dict):
        return None
    auth = cfg.get("auth")
    tok = auth.get("accessToken") if isinstance(auth, dict) else None
    base = cfg.get("baseURL") or f"http://127.0.0.1:{cfg.get('port', 23374)}"
    if not isinstance(tok, str) or not tok.strip() or not isinstance(base, str):
        return None
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return None
    return base.rstrip("/"), tok.strip()


def _desktop_http_get(base_url: str, token: str, path: str, *, timeout: float = 20.0) -> Any:
    req = urllib.request.Request(
        base_url + path,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESULT + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise RequestError("unauthorized", "Beeper target returned HTTP 401 unauthorized") from None
        if exc.code == 403:
            raise RequestError("forbidden", "Beeper target returned HTTP 403 forbidden") from None
        if exc.code == 429:
            raise RequestError("rate_limited", "Beeper target rate limited the request") from None
        if exc.code == 404:
            raise RequestError("not_found", "Requested Beeper item was not found") from None
        raise RequestError("beeper_operation_failed", f"Beeper target returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, TimeoutError) or "timed out" in str(exc).lower():
            raise RequestError("timeout", "Beeper Desktop API timed out") from None
        raise RequestError("unavailable", "Beeper Desktop API is unreachable") from None
    except TimeoutError:
        raise RequestError("timeout", "Beeper Desktop API timed out") from None
    if len(raw) > MAX_RESULT:
        raise RequestError("result_too_large", "Beeper returned too much data; narrow the request")
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RequestError("invalid_cli_response", "Beeper Desktop API returned invalid JSON") from None


def _desktop_health_probe(base_url: str, token: str) -> dict[str, Any]:
    t0 = time.monotonic()
    http_ok = False
    try:
        req = urllib.request.Request(base_url + "/health")
        with urllib.request.urlopen(req, timeout=HEALTH_PROBE_TIMEOUT_SECONDS) as resp:
            http_ok = resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise RequestError("unauthorized", "Beeper health endpoint returned HTTP 401") from None
        raise RequestError("unavailable", f"Beeper health endpoint returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        if "timed out" in str(exc).lower():
            raise RequestError("timeout", "Beeper health endpoint timed out") from None
        raise RequestError("unavailable", "Beeper server is unreachable") from None
    except TimeoutError:
        raise RequestError("timeout", "Beeper health endpoint timed out") from None

    accounts = _desktop_http_get(base_url, token, "/v1/accounts", timeout=HEALTH_PROBE_TIMEOUT_SECONDS)
    if not isinstance(accounts, list):
        raise RequestError("invalid_cli_response", "Unexpected Beeper /v1/accounts response")
    latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
    return {
        "status": "connected_operational" if http_ok else "connected_degraded",
        "http_health": http_ok,
        "account_count": len(accounts),
        "api_latency_ms": latency_ms,
        "transport": "desktop-api",
    }


def _resolve_account_ids(base_url: str, token: str, selector: str) -> list[str]:
    accounts = _desktop_http_get(base_url, token, "/v1/accounts", timeout=15.0)
    if not isinstance(accounts, list):
        return [selector]
    low = selector.lower()
    matched = [
        str(a.get("accountID"))
        for a in accounts
        if isinstance(a, dict) and a.get("accountID") and (
            str(a.get("accountID")).lower() == low
            or str(a.get("accountID")).lower().startswith(low + ".")
            or str(a.get("network", "")).lower() == low
        )
    ]
    return matched or [selector]


def _chat_matches_query(chat: dict[str, Any], words: list[str]) -> bool:
    parts = [
        str(chat.get("title") or ""),
        str(chat.get("id") or ""),
        str(chat.get("localChatID") or ""),
        str(chat.get("description") or ""),
    ]
    participants = chat.get("participants")
    pitems = participants.get("items", []) if isinstance(participants, dict) else (participants if isinstance(participants, list) else [])
    for p in pitems:
        if isinstance(p, dict):
            parts.extend(str(p.get(k) or "") for k in ("fullName", "username", "phoneNumber", "email", "id"))
    haystack = " ".join(parts).lower()
    return all(w in haystack for w in words)


def _resolve_cursor_args(args: dict[str, Any]) -> tuple[str, str | None]:
    """Validate and normalize cursor/direction or before_cursor/after_cursor pagination."""
    has_before = args.get("before_cursor") is not None
    has_after = args.get("after_cursor") is not None
    has_cursor = args.get("cursor") is not None
    raw_dir = args.get("direction")
    if has_before and has_after:
        raise RequestError("invalid_argument", "Specify only one of before_cursor or after_cursor")
    if has_cursor and (has_before or has_after):
        raise RequestError("invalid_argument", "Specify cursor or before_cursor/after_cursor, not both")
    if raw_dir is not None:
        direction = _string(raw_dir, "direction", maximum=16).lower()
        if direction not in {"before", "after"}:
            raise RequestError("invalid_argument", "direction must be 'before' or 'after'")
    else:
        direction = "after" if has_after else "before"
    if has_before:
        return "before", _string(args["before_cursor"], "before_cursor")
    if has_after:
        return "after", _string(args["after_cursor"], "after_cursor")
    if has_cursor:
        return direction, _string(args["cursor"], "cursor")
    return direction, None


def _message_page_envelope(tool: str, page: dict[str, Any], requested_limit: int) -> dict[str, Any]:
    items = page.get("items") if isinstance(page, dict) else None
    if not isinstance(items, list):
        items = []
    oldest = page.get("oldestCursor") if isinstance(page, dict) else None
    newest = page.get("newestCursor") if isinstance(page, dict) else None
    if not isinstance(newest, str) and items and isinstance(items[0], dict):
        newest = items[0].get("sortKey")
    if not isinstance(oldest, str) and items and isinstance(items[-1], dict):
        oldest = items[-1].get("sortKey")
    has_more = bool(page.get("hasMore")) if isinstance(page, dict) else False
    out: dict[str, Any] = {
        "tool": tool,
        "result": {
            "data": items,
            "hasMore": has_more,
            "oldestCursor": oldest,
            "newestCursor": newest,
        },
    }
    if tool == "list_messages":
        if isinstance(newest, str):
            out["newest_cursor"] = newest
        if isinstance(oldest, str):
            out["oldest_cursor"] = oldest
        out["has_more"] = has_more
        out["returned_count"] = len(items)
        out["requested_limit"] = requested_limit
    return out


def _execute_desktop_api(tool: str, args: dict[str, Any], base_url: str, token: str) -> dict[str, Any]:
    """Execute read tools over loopback Desktop API (~0.1-1.6s, avoiding 155MB CLI startup)."""
    if tool == "get_accounts":
        data = _desktop_http_get(base_url, token, "/v1/accounts", timeout=15.0)
        return {"tool": tool, "result": {"data": data}}

    if tool == "show_account":
        account = _string(args.get("account"), "account", maximum=256)
        data = _desktop_http_get(base_url, token, "/v1/accounts", timeout=15.0)
        matches = [a for a in (data if isinstance(data, list) else []) if isinstance(a, dict) and (a.get("accountID") == account or a.get("id") == account)]
        if not matches:
            raise RequestError("not_found", "Requested Beeper account was not found")
        return {"tool": tool, "result": matches[0]}

    if tool == "list_chats":
        limit = _limit(args.get("limit"))
        params: list[tuple[str, str]] = []
        bool_filters = {
            k: args[k]
            for k in ("archived", "pinned", "muted", "unread", "low_priority")
            if args.get(k) is not None
        }
        fetch_limit = 100 if bool_filters else limit
        params.append(("limit", str(fetch_limit)))
        c_dir, c_val = _resolve_cursor_args(args)
        if c_val is not None:
            params.extend([("direction", c_dir), ("cursor", c_val)])
        if args.get("account") is not None:
            for aid in _resolve_account_ids(base_url, token, _string(args["account"], "account", maximum=256)):
                params.append(("accountIDs", aid))
        page = _desktop_http_get(base_url, token, "/v1/chats?" + urllib.parse.urlencode(params), timeout=25.0)
        items = page.get("items", []) if isinstance(page, dict) else []
        if bool_filters:
            filtered = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                if "archived" in bool_filters and bool(item.get("isArchived")) is not bool(bool_filters["archived"]):
                    continue
                if "pinned" in bool_filters and bool(item.get("isPinned")) is not bool(bool_filters["pinned"]):
                    continue
                if "muted" in bool_filters and bool(item.get("isMuted")) is not bool(bool_filters["muted"]):
                    continue
                if "low_priority" in bool_filters and bool(item.get("isLowPriority")) is not bool(bool_filters["low_priority"]):
                    continue
                if "unread" in bool_filters and (int(item.get("unreadCount") or 0) > 0) is not bool(bool_filters["unread"]):
                    continue
                filtered.append(item)
                if len(filtered) >= limit:
                    break
            items = filtered
        has_more = bool(page.get("hasMore")) if isinstance(page, dict) else False
        oldest = page.get("oldestCursor") if isinstance(page, dict) else None
        newest = page.get("newestCursor") if isinstance(page, dict) else None
        return {
            "tool": tool,
            "result": {
                "data": items[:limit],
                "hasMore": has_more,
                "oldestCursor": oldest,
                "newestCursor": newest,
            },
            "has_more": has_more,
            "oldest_cursor": oldest,
            "newest_cursor": newest,
            "returned_count": len(items[:limit]),
        }

    if tool == "get_chat":
        cid = _string(args.get("chat_id"), "chat_id")
        chat = _desktop_http_get(base_url, token, f"/v1/chats/{urllib.parse.quote(cid, safe='')}", timeout=15.0)
        return {"tool": tool, "result": chat}

    if tool == "search_chats":
        # Avoid /v1/chats/search (stalls >20s in beeper-server 4.3.386); scan recent
        # paginated /v1/chats?limit=100 slices safely with a strict time/page budget.
        query = _string(args.get("query"), "query", maximum=300)
        limit = _limit(args.get("limit"))
        words = [w for w in query.lower().split() if w]
        matches: list[dict[str, Any]] = []
        seen_chats: set[tuple[str, str]] = set()
        seen_cursors: set[str] = set()
        cursor: str | None = None
        partial_reason = None
        deadline = time.monotonic() + 4.5
        for page_number in range(MAX_SEARCH_CHAT_PAGES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                partial_reason = "timeout"
                break
            qparams = [("limit", "100")]
            if cursor:
                qparams.extend([("direction", "before"), ("cursor", cursor)])
            try:
                page = _desktop_http_get(
                    base_url, token, "/v1/chats?" + urllib.parse.urlencode(qparams),
                    timeout=remaining,
                )
            except RequestError as exc:
                if not page_number or exc.code != "timeout":
                    raise
                partial_reason = "timeout"
                break
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise RequestError("invalid_cli_response", "Expected a Beeper chat list")
            for item in page["items"]:
                if not isinstance(item, dict) or not _chat_matches_query(item, words):
                    continue
                chat_id = item.get("id") or item.get("localChatID")
                if isinstance(chat_id, str) and chat_id:
                    identity = (str(item.get("accountID", "")), chat_id)
                    if identity in seen_chats:
                        continue
                    seen_chats.add(identity)
                matches.append(item)
            if len(matches) > limit or (len(matches) == limit and page.get("hasMore")):
                partial_reason = "result_limit"
                break
            if not page.get("hasMore"):
                break
            cursor = page.get("oldestCursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                partial_reason = "invalid_or_repeated_cursor"
                break
            seen_cursors.add(cursor)
        else:
            partial_reason = "page_limit"
        return {
            "tool": tool,
            "result": {"data": matches[:limit]},
            "partial": partial_reason is not None,
            "partial_reason": partial_reason,
        }

    if tool == "list_messages":
        cid = _string(args.get("chat_id"), "chat_id")
        limit = _limit(args.get("limit"))
        params = [("limit", str(limit))]
        c_dir, c_val = _resolve_cursor_args(args)
        if c_val is not None:
            params.extend([("direction", c_dir), ("cursor", c_val)])
        page = _desktop_http_get(
            base_url,
            token,
            f"/v1/chats/{urllib.parse.quote(cid, safe='')}/messages?" + urllib.parse.urlencode(params),
            timeout=25.0,
        )
        return _message_page_envelope(tool, page if isinstance(page, dict) else {}, limit)

    if tool == "search_messages":
        limit = _limit(args.get("limit"))
        params = [("limit", str(limit))]
        if args.get("query") is not None:
            params.append(("query", _string(args["query"], "query", maximum=300)))
        if args.get("chat_id") is not None:
            params.append(("chatIDs", _string(args["chat_id"], "chat_id", maximum=512)))
        if args.get("account") is not None:
            for aid in _resolve_account_ids(base_url, token, _string(args["account"], "account", maximum=256)):
                params.append(("accountIDs", aid))
        if args.get("after") is not None:
            params.append(("dateAfter", _string(args["after"], "after", maximum=40)))
        if args.get("before") is not None:
            params.append(("dateBefore", _string(args["before"], "before", maximum=40)))
        page = _desktop_http_get(base_url, token, "/v1/messages/search?" + urllib.parse.urlencode(params), timeout=25.0)
        return {"tool": tool, "result": {"data": page.get("items", []) if isinstance(page, dict) else [], **{k: page[k] for k in ("hasMore", "oldestCursor", "newestCursor", "chats") if isinstance(page, dict) and k in page}}}

    if tool in {"get_message", "message_context"}:
        cid = _string(args.get("chat_id"), "chat_id")
        mid = _string(args.get("message_id"), "message_id")
        before_n = _limit(args.get("before"), 10) if tool == "message_context" else 0
        after_n = _limit(args.get("after"), 10) if tool == "message_context" else 0
        page = _desktop_http_get(
            base_url,
            token,
            f"/v1/chats/{urllib.parse.quote(cid, safe='')}/messages?limit=100",
            timeout=25.0,
        )
        items = page.get("items", []) if isinstance(page, dict) else []
        idx = next((i for i, m in enumerate(items) if isinstance(m, dict) and str(m.get("id")) == mid), None)
        if idx is None:
            raise RequestError("not_found", "Requested message was not found in recent chat history")
        if tool == "get_message":
            return {"tool": tool, "result": items[idx]}
        lo = max(0, idx - after_n)
        hi = min(len(items), idx + before_n + 1)
        return {"tool": tool, "result": {"message": items[idx], "context": items[lo:hi]}}

    raise RequestError("forbidden", "Unsupported Beeper Desktop REST tool")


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
        if result.returncode in {-2, -15, 130, 143}:
            raise RequestError("cancelled", "Beeper command interrupted")
        diagnostic = (result.stderr or b"").lower()
        code = "unauthorized" if b"401" in diagnostic or b"unauthorized" in diagnostic else (
            "forbidden" if b"403" in diagnostic or b"forbidden" in diagnostic else "beeper_operation_failed")
        if code == "beeper_operation_failed" and (
            result.returncode == 124 or b"deadline exceeded" in diagnostic or b"timed out" in diagnostic
        ):
            code = "timeout"
        raise RequestError(code, "Beeper CLI operation failed; check target authorization and service health")
    if binary:
        if len(result.stdout) > MAX_RESULT:
            raise RequestError("result_too_large", "Attachment exceeds the transfer limit")
        return result.stdout
    return json.dumps(_parse_json_result(result.stdout), ensure_ascii=False, separators=(",", ":")).encode()


_ORIGINAL_RUN = _run


def execute(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise RequestError("invalid_argument", "arguments must be an object")
    if tool == "health_probe":
        _only(args, set())
        target = _desktop_target_config()
        if target is None:
            raise RequestError("unavailable", "Beeper target configuration unavailable for health probe")
        return _desktop_health_probe(*target)
    argv = command(tool, args)
    if tool in _REST_READ_TOOLS and _run is _ORIGINAL_RUN:
        target = _desktop_target_config()
        if target is not None:
            return _execute_desktop_api(tool, args, *target)
    read_timeout = READ_TIMEOUT_SECONDS + 5 if tool in READ_TOOLS else 60
    if tool == "download_attachment":
        raw = _run(argv, timeout=read_timeout, binary=True)
        if 4 * ((len(raw) + 2) // 3) + 128 > MAX_RESULT:
            raise RequestError("result_too_large", "Encoded attachment exceeds the result limit")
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
