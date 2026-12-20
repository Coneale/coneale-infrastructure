#!/usr/bin/env python3
"""Install the owner-approved, persistent AWARESPAN SSH trust record."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import stat
import tempfile

POLICY_ID = "awarespan-training-owner-persistent"
POLICY = {
    "policy_mode": "persistent",
    "target": "awarespan-training",
    "node_id": "pi5",
    "operation": "remote_ssh_admin",
    "unrestricted_shell": True,
    "skip_per_command_approval": True,
    "allowed_client_ids": ["oauth-7555f9201071d30019d85cbc"],
    "allowed_users": ["hermes-owner"],
    "authorized_by": "owner",
    "reason": "Owner-approved persistent full SSH access for AWARESPAN training until revoked",
}

def merged_policy(current: object) -> dict:
    if current is None:
        data = {"version": 1, "policies": {}}
    elif isinstance(current, dict) and current.get("version") == 1 and isinstance(current.get("policies"), dict):
        data = {**current, "policies": dict(current["policies"])}
    else:
        raise ValueError("Existing remote SSH policy file has an unsupported schema; refusing to overwrite")
    data["policies"][POLICY_ID] = dict(POLICY)
    return data

def install(path: Path) -> None:
    if os.geteuid() != 0:
        raise PermissionError("Persistent AWARESPAN SSH policy installation requires root")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    current = None
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("Existing SSH policy file has unsafe type, ownership, or permissions")
        current = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    data = merged_policy(current)
    fd, tmp = tempfile.mkstemp(prefix=".awarespan-ssh-policy-", dir=path.parent)
    try:
        os.fchown(fd, 0, 0)
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", type=Path, required=True)
    args = parser.parse_args()
    install(args.install)
    print("Persistent AWARESPAN SSH policy installed; unrelated target policies preserved.")

if __name__ == "__main__":
    main()
