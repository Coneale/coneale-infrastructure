"""Exact owner-approved worker administration tickets."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

OPERATIONS = {"admin_exec", "package_manage", "remote_ssh_admin"}
SIGNING_KEY = Path("/etc/personal-ai/worker-admin-signing.pem")
APPROVAL_TICKET_TTL_SECONDS = 180


def validate_admin_request(payload):
    if not isinstance(payload, dict) or set(payload) != {"argv", "timeout"}:
        raise ValueError("Use exactly argv and timeout")
    a = payload["argv"]
    if not isinstance(a, list) or not 1 <= len(a) <= 32 or any(not isinstance(x, str) or not x or "\x00" in x or len(x) > 1000 for x in a):
        raise ValueError("Use a literal nonempty argv array")
    if not a[0].startswith("/") or type(payload["timeout"]) is not int or not 1 <= payload["timeout"] <= 110:
        raise ValueError("Use an absolute executable path and timeout 1-110")
    return payload


def validate_operation(operation, payload, *, temporary_policy=None):
    if operation == "admin_exec":
        return validate_admin_request(payload)
    if operation == "package_manage":
        from control_plane.package_management import validate_package_request
        return validate_package_request(payload)
    if operation == "remote_ssh_admin":
        from control_plane.remote_ssh import validate_remote_ssh_request
        return validate_remote_ssh_request(payload, temporary_policy=temporary_policy)
    raise ValueError("Unknown privileged operation")


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def command_digest(operation, payload):
    return hashlib.sha256(canonical({"operation": operation, "payload": payload})).hexdigest()


def task_approval_digest(task):
    op = str(task.get("operation") or "")
    payload = task.get("payload")
    body = {
        "task_id": str(task.get("task_id") or ""),
        "client_id": str(task.get("client_id") or ""),
        "user_identity": str(task.get("user_identity") or ""),
        "target_node": str(task.get("target_node") or ""),
        "operation": op,
        "payload": payload,
        "command_digest": command_digest(op, payload),
        "approval_reason": str(task.get("approval_reason") or ""),
        "approval_consequences": str(task.get("approval_consequences") or ""),
    }
    return hashlib.sha256(canonical(body)).hexdigest()


def signer_ready(key=None):
    key = SIGNING_KEY if key is None else Path(key)
    try:
        info = key.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not stat.S_IMODE(info.st_mode) & 0o027 and os.access(key, os.R_OK)
    except OSError:
        return False


def signed_ticket(task, key=None, *, temp_access_path=None):
    key = SIGNING_KEY if key is None else Path(key)
    temp_policy = None
    temp_policy_id = task.get("temporary_policy_id")
    if task.get("operation") == "remote_ssh_admin" and temp_policy_id:
        from control_plane.remote_ssh import DEFAULT_TEMP_ACCESS_PATH, load_temporary_access_policy

        temp_policy = load_temporary_access_policy(
            target_name=(task.get("payload") or {}).get("target"),
            node_id=task.get("target_node"),
            client_id=task.get("client_id"),
            user_identity=task.get("user_identity"),
            policy_id=temp_policy_id,
            path=DEFAULT_TEMP_ACCESS_PATH if temp_access_path is None else temp_access_path,
        )
        if temp_policy is None:
            raise ValueError("Temporary AWARESPAN access policy expired or missing")
    is_temp_authorized = bool(temp_policy and temp_policy.get("skip_per_command_approval"))
    if task.get("status") != "running":
        raise ValueError("Independent owner approval required")
    if not is_temp_authorized and (task.get("approved") is not True or task.get("requires_approval") is not True):
        raise ValueError("Independent owner approval required")
    validate_operation(task["operation"], task["payload"], temporary_policy=temp_policy)
    computed_digest = task_approval_digest(task)
    stored_digest = task.get("approval_digest")
    if stored_digest and stored_digest != computed_digest:
        raise ValueError("Task payload or identity does not match owner approval")
    if task["operation"] == "remote_ssh_admin" and not stored_digest:
        raise ValueError("Owner approval digest missing")
    expires_at = task.get("approval_expires_at")
    if expires_at:
        exp_dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        if exp_dt <= datetime.now(timezone.utc):
            raise ValueError("Owner approval expired")
    claims = {
        "version": 2,
        "task_id": task["task_id"],
        "node_id": task["target_node"],
        "client_id": str(task.get("client_id") or ""),
        "user_identity": str(task.get("user_identity") or ""),
        "operation": task["operation"],
        "payload": task["payload"],
        "command_digest": command_digest(task["operation"], task["payload"]),
        "approval_reason": str(task.get("approval_reason") or ""),
        "approval_consequences": str(task.get("approval_consequences") or ""),
        "approval_digest": stored_digest or computed_digest,
        "expires": int(time.time()) + APPROVAL_TICKET_TTL_SECONDS,
    }
    if not signer_ready(key):
        raise ValueError("Signer is not a protected root-owned key")
    return sign_claims(claims, key)

def sign_claims(claims,key):
    raw=canonical(claims)
    with tempfile.TemporaryDirectory(prefix="coneale-admin-sign-") as d:
        message=Path(d)/"claims"
        message.write_bytes(raw)
        result=subprocess.run(["/usr/bin/openssl","pkeyutl","-sign","-rawin","-inkey",str(key),"-in",str(message)],capture_output=True,timeout=5,check=True)
    if len(result.stdout)!=64:raise ValueError("Invalid signature")
    return base64.urlsafe_b64encode(canonical({"claims":claims,"signature":base64.b64encode(result.stdout).decode()})).decode()
