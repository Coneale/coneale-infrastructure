"""SSH registrations reference reviewed SSH targets, never worker enrollment or keys."""

import json
import subprocess
from datetime import datetime, timezone

from control_plane.remote_ssh import (
    load_target_registry,
    build_ssh_argv,
    classify_ssh_failure,
    is_read_only_remote_ssh,
)


def initialize(store):
    with store.connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS ssh_nodes (target TEXT PRIMARY KEY, label TEXT NOT NULL, policy TEXT NOT NULL, enabled INTEGER NOT NULL, clients TEXT NOT NULL, checked_at TEXT, health TEXT NOT NULL DEFAULT 'unverified')"
        )


def inventory(store):
    initialize(store)
    with store.connect() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM ssh_nodes ORDER BY target")]
    for row in rows:
        row["allowed_client_ids"] = json.loads(row.pop("clients"))
        row.update(
            kind="ssh_only", execution_allowed=False, enabled=bool(row["enabled"])
        )
    return rows


def candidates():
    # No key paths, tokens or raw SSH options are exposed.
    return [
        {
            "target": name,
            "host": cfg["host"],
            "remote_user": cfg["remote_user"],
            "max_privilege": "admin" if cfg.get("allow_privileged") else "operator",
        }
        for name, cfg in load_target_registry().items()
    ]


def save(store, target, label, policy, enabled, clients):
    cfg = load_target_registry().get(target)
    if cfg is None:
        raise ValueError(
            "Target must already exist in the owner-reviewed SSH configuration"
        )
    if policy == "admin" and not cfg.get("allow_privileged"):
        raise ValueError(
            "Registration cannot expand the configured SSH privilege ceiling"
        )
    initialize(store)
    with store.connect() as db:
        db.execute(
            "INSERT INTO ssh_nodes(target,label,policy,enabled,clients) VALUES(?,?,?,?,?) ON CONFLICT(target) DO UPDATE SET label=excluded.label,policy=excluded.policy,enabled=excluded.enabled,clients=excluded.clients",
            (target, label, policy, int(enabled), json.dumps(clients)),
        )
    return next(r for r in inventory(store) if r["target"] == target)


def enforce(store, target, client_id, payload):
    row = next((r for r in inventory(store) if r["target"] == target), None)
    if row is None:
        return  # Existing reviewed temporary/persistent policies remain authoritative.
    if not row["enabled"] or client_id not in row["allowed_client_ids"]:
        raise PermissionError(
            "SSH registration is disabled or this client has no access"
        )
    if payload.get("privileged", True) and row["policy"] != "admin":
        raise PermissionError("SSH policy does not grant privilege escalation")
    if row["policy"] == "read_only" and not is_read_only_remote_ssh(
        {**payload, "target": target}
    ):
        raise PermissionError("SSH registration permits read-only operations")


def validate(store, target):
    row = next((r for r in inventory(store) if r["target"] == target), None)
    if row is None:
        raise ValueError("SSH registration not found")
    cfg = load_target_registry().get(target)
    if not cfg:
        raise ValueError("Reviewed SSH configuration is unavailable")
    # Fixed health probe must also be permitted by the existing command policy.
    argv = build_ssh_argv(cfg, {"argv": ["uname", "-m"], "privileged": False})
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=12,
            check=False,
        )
        health = (
            classify_ssh_failure(
                result.returncode, result.stderr.decode(errors="replace")
            )
            or "ready"
        )
    except subprocess.TimeoutExpired:
        health = "ssh_timeout"
    checked = datetime.now(timezone.utc).isoformat()
    with store.connect() as db:
        db.execute(
            "UPDATE ssh_nodes SET health=?,checked_at=? WHERE target=?",
            (health, checked, target),
        )
    return {
        "target": target,
        "health": health,
        "checked_at": checked,
        "execution_allowed": False,
    }
