#!/usr/bin/env python3
"""Resumable binary transfers. Run as the workspace owner through the task runner.

No credentials or payloads are logged. Metadata/chunks expire after an hour.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import time

CHUNK = 4096
MAX_FILE = 128 * 1024 * 1024
TTL = 3600
MAX_CLIENT = 4
MAX_TOTAL = 16
ROOTS = {
    "workspace": Path.home() / "hermes-workspace",
    "infrastructure": Path.home() / "projects/personal-ai-infrastructure",
}
STATE = Path.home() / ".local/share/coneale/transfers"
SHA = re.compile(r"^[a-f0-9]{64}$")


def directory(root, path):
    if root not in ROOTS or not isinstance(path, str) or len(path) > 1024:
        raise ValueError("Use an explicit permitted root and relative path")
    pieces = path.split("/")
    if any(not p or p.startswith(".") or len(p) > 255 or "\0" in p for p in pieces):
        raise ValueError("Hidden paths, traversal and empty components are forbidden")
    # Open every ancestor, including configured root ancestors, without following links.
    full = ROOTS[root].absolute()
    fd = os.open("/", os.O_DIRECTORY)
    try:
        for component in [*full.parts[1:], *pieces[:-1]]:
            child = os.open(component, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, pieces[-1]
    except BaseException:
        os.close(fd)
        raise


def digest_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_request(req):
    allowed = {
        "begin": {"direction", "root", "path", "size", "sha256"},
        "status": {"transfer_id"},
        "abort": {"transfer_id"},
        "chunk": {"transfer_id", "offset", "data", "sha256"},
        "read": {"transfer_id", "offset"},
        "finish": {"transfer_id"},
    }
    if not isinstance(req, dict) or req.get("action") not in allowed:
        raise ValueError("Unsupported transfer action")
    if set(req) - (allowed[req["action"]] | {"action"}):
        raise ValueError("Unsupported transfer fields")
    if len(json.dumps(req).encode()) > 8192:
        raise ValueError("Transfer request exceeds 8 KiB; use 4096-byte chunks")
    if req["action"] != "begin" and not re.fullmatch(
        r"[a-f0-9]{32}", str(req.get("transfer_id", ""))
    ):
        raise ValueError("Invalid transfer identifier")
    if req["action"] in {"read", "chunk"} and (
        type(req.get("offset")) is not int or req["offset"] < 0
    ):
        raise ValueError("Invalid byte offset")
    if req["action"] == "chunk":
        if not isinstance(req.get("data"), str) or len(req["data"]) > 5464:
            raise ValueError("Chunk exceeds 4096 bytes")
        if not SHA.fullmatch(str(req.get("sha256", ""))):
            raise ValueError("Chunk SHA-256 required")
    if req["action"] == "begin":
        if req.get("direction") not in {"upload", "download"}:
            raise ValueError("direction must be upload or download")
        if req["direction"] == "upload":
            if type(req.get("size")) is not int or not 0 <= req["size"] <= MAX_FILE:
                raise ValueError("File size must be 0..128 MiB")
            if not SHA.fullmatch(str(req.get("sha256", ""))):
                raise ValueError("Expected final SHA-256 required")
    return req


def operate(req, principal, scopes, *, state=None, now=None):
    req = validate_request(req)
    if not isinstance(principal, str) or not principal:
        raise ValueError("Authenticated client/node binding required")
    now = time.time() if now is None else now
    state = Path(state or STATE)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = state.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ValueError("Unsafe transfer state directory")
    # One per-worker lock serializes chunks, expiry, quotas and publication.
    lock_fd = os.open(state / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db_path = state / "sessions.sqlite"
        if db_path.is_symlink():
            raise ValueError("Unsafe transfer metadata")
        with sqlite3.connect(db_path) as db:
            db.row_factory = sqlite3.Row
            os.chmod(db_path, 0o600)
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, principal TEXT, direction TEXT, root TEXT, path TEXT, size INTEGER, sha TEXT, offset INTEGER, expires REAL, status TEXT)"
            )
            for row in db.execute(
                "SELECT id FROM sessions WHERE expires<=?", (now,)
            ).fetchall():
                (state / row["id"]).unlink(missing_ok=True)
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.commit()  # Expiry persists even when the requested session no longer exists.
            # Remove abandoned parts from interrupted begin transactions.
            known = {r[0] for r in db.execute("SELECT id FROM sessions")}
            for item in state.iterdir():
                if re.fullmatch(r"[a-f0-9]{32}", item.name) and item.name not in known:
                    item.unlink(missing_ok=True)
            action = req["action"]
            if action == "begin":
                direction = req["direction"]
                needed = "files:write" if direction == "upload" else "files:read"
                if needed not in scopes:
                    raise PermissionError(needed + " required")
                if (
                    db.execute("SELECT count(*) FROM sessions").fetchone()[0]
                    >= MAX_TOTAL
                    or db.execute(
                        "SELECT count(*) FROM sessions WHERE principal=?", (principal,)
                    ).fetchone()[0]
                    >= MAX_CLIENT
                ):
                    raise ValueError(
                        "Concurrent transfer limit reached; abort old sessions"
                    )
                fd, name = directory(req.get("root"), req.get("path"))
                tid = secrets.token_hex(16)
                part = state / tid
                try:
                    if direction == "upload":
                        try:
                            os.stat(name, dir_fd=fd, follow_symlinks=False)
                        except FileNotFoundError:
                            pass
                        else:
                            raise ValueError(
                                "Destination exists; transfers never overwrite files"
                            )
                        part.touch(mode=0o600, exist_ok=False)
                        size, sha = req["size"], req["sha256"]
                    else:
                        source = os.open(
                            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                        )
                        with os.fdopen(source, "rb") as src, open(part, "xb") as dst:
                            os.chmod(part, 0o600)
                            st = os.fstat(src.fileno())
                            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
                                raise ValueError(
                                    "Source must be a regular file <=128 MiB"
                                )
                            size = 0
                            while chunk := src.read(1024 * 1024):
                                size += len(chunk)
                                if size > MAX_FILE:
                                    raise ValueError("Source exceeds size limit")
                                dst.write(chunk)
                            dst.flush()
                            os.fsync(dst.fileno())
                        sha = digest_file(part)
                    db.execute(
                        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            tid,
                            principal,
                            direction,
                            req["root"],
                            req["path"],
                            size,
                            sha,
                            0,
                            now + TTL,
                            "open",
                        ),
                    )
                except BaseException:
                    part.unlink(missing_ok=True)
                    raise
                finally:
                    os.close(fd)
                req = {"transfer_id": tid}
                action = "status"
            row = db.execute(
                "SELECT * FROM sessions WHERE id=? AND principal=?",
                (req["transfer_id"], principal),
            ).fetchone()
            if row is None:
                raise ValueError(
                    "Transfer not found, expired or not owned by this client/node"
                )
            row = dict(row)
            needed = "files:write" if row["direction"] == "upload" else "files:read"
            if needed not in scopes:
                raise PermissionError(needed + " required")
            part = state / row["id"]
            if action == "abort":
                part.unlink(missing_ok=True)
                db.execute("DELETE FROM sessions WHERE id=?", (row["id"],))
                return {"ok": True, "status": "aborted"}
            if action in {"read", "chunk"}:
                if row["status"] != "open":
                    raise ValueError("Transfer is already complete")
                offset = req["offset"]
                if offset > row["size"] or offset % CHUNK:
                    raise ValueError("Use aligned offsets within the file")
                if action == "read":
                    if row["direction"] != "download":
                        raise ValueError("read requires a download session")
                    with open(part, "rb") as f:
                        f.seek(offset)
                        data = f.read(CHUNK)
                    return {
                        "ok": True,
                        "offset": offset,
                        "data": base64.b64encode(data).decode(),
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "next_offset": offset + len(data),
                        "eof": offset + len(data) == row["size"],
                    }
                if row["direction"] != "upload":
                    raise ValueError("chunk requires an upload session")
                data = base64.b64decode(req["data"], validate=True)
                if len(data) != min(CHUNK, row["size"] - offset) or not data:
                    raise ValueError("Incomplete or oversized chunk")
                if hashlib.sha256(data).hexdigest() != req["sha256"]:
                    raise ValueError("Chunk checksum mismatch")
                if offset > row["offset"]:
                    raise ValueError(
                        "Missing earlier chunks; resume at acknowledged offset"
                    )
                with open(part, "r+b") as f:
                    f.seek(offset)
                    if offset < row["offset"]:
                        if f.read(len(data)) != data:
                            raise ValueError("Conflicting duplicate chunk")
                    else:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                        row["offset"] += len(data)
                        db.execute(
                            "UPDATE sessions SET offset=? WHERE id=?",
                            (row["offset"], row["id"]),
                        )
            if action == "finish" and row["status"] == "open":
                if row["direction"] == "upload" and row["offset"] != row["size"]:
                    raise ValueError("Upload incomplete")
                if (
                    part.stat().st_size != row["size"]
                    or digest_file(part) != row["sha"]
                ):
                    raise ValueError("Final file checksum mismatch")
                if row["direction"] == "upload":
                    fd, name = directory(row["root"], row["path"])
                    tmp = ".coneale-transfer-" + row["id"]
                    try:
                        # Temporary output is in destination directory: cross-device safe.
                        try:
                            os.unlink(tmp, dir_fd=fd)
                        except FileNotFoundError:
                            pass
                        out = os.open(
                            tmp,
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=fd,
                        )
                        with os.fdopen(out, "wb") as dst, open(part, "rb") as src:
                            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                                dst.write(chunk)
                            dst.flush()
                            os.fsync(dst.fileno())
                        try:
                            os.link(
                                tmp,
                                name,
                                src_dir_fd=fd,
                                dst_dir_fd=fd,
                                follow_symlinks=False,
                            )
                        except FileExistsError:
                            # Recovery after publish succeeded but controller acknowledgement was lost.
                            existing = os.open(
                                name,
                                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                dir_fd=fd,
                            )
                            with os.fdopen(existing, "rb") as f:
                                info = os.fstat(f.fileno())
                                if (
                                    not stat.S_ISREG(info.st_mode)
                                    or info.st_size != row["size"]
                                ):
                                    raise ValueError(
                                        "Destination conflicts with completed upload"
                                    )
                                h = hashlib.sha256()
                                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                                    h.update(chunk)
                                if h.hexdigest() != row["sha"]:
                                    raise ValueError(
                                        "Destination conflicts with completed upload"
                                    )
                        os.fsync(fd)
                    finally:
                        try:
                            os.unlink(tmp, dir_fd=fd)
                        except FileNotFoundError:
                            pass
                        os.close(fd)
                row["status"] = "complete"
                db.execute(
                    "UPDATE sessions SET status='complete' WHERE id=?", (row["id"],)
                )
                db.commit()  # Persist completion before deleting bytes needed for crash recovery.
                part.unlink(missing_ok=True)
            return {
                "ok": True,
                "transfer_id": row["id"],
                "direction": row["direction"],
                "status": row["status"],
                "size": row["size"],
                "sha256": row["sha"],
                "offset": row["offset"],
                "chunk_size": CHUNK,
                "expires_at": row["expires"],
            }


def main():
    try:
        envelope = json.loads(sys.argv[1])
        result = operate(envelope["request"], envelope["principal"], envelope["scopes"])
        print(json.dumps(result))
    except (ValueError, OSError, PermissionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:300]}))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
