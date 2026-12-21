"""Fixed Oracle Lightning CLI/SSH adapter, executed as the existing opc identity."""

from __future__ import annotations
import json, os, socket, struct, subprocess, pwd
from control_plane.remote_ssh import build_ssh_argv

CLI = "/home/opc/.local/bin/lightning"
STUDIO = "scratch-studio-devbox"
TEAMSPACE = "default-project"
SSH_TARGET = {
    "host": "ssh.lightning.ai",
    "remote_user": "s_01mact31m9ts4txxvede95f2tj",
    "local_user": "opc",
    "port": 22,
    "identity_file": "/home/opc/.ssh/lightning_ed25519",
    "known_hosts_file": "/home/opc/.ssh/lightning_known_hosts",
    "connect_timeout": 8,
    "allow_privileged": False,
    "allowed_commands": ["true", "systemctl"],
    "unrestricted_admin": False,
}


def classify(returncode, stdout, stderr):
    text = (stdout + "\n" + stderr).lower()
    # The gateway may append publickey denial to its explicit sleeping message.
    if "studio" in text and "is not running" in text:
        return "studio_stopped"
    if "temporarily_unavailable" in text or "temporarily unavailable" in text:
        return "provider_temporarily_unavailable"
    if "unauthenticated" in text or "not logged in" in text:
        return "provider_login_required"
    if "host key verification failed" in text:
        return "ssh_host_key_failed"
    if "permission denied" in text:
        return "ssh_authentication_failed"
    return "provider_command_failed" if returncode else ""


class Provider:
    def __init__(self, run=subprocess.run):
        self.run = run

    def command(self, argv, timeout=25):
        p = self.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
            env={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": "/home/opc",
                "USER": "opc",
                "LANG": "C.UTF-8",
                "LIGHTNING_TEAMSPACE": TEAMSPACE,
                "LIGHTNING_DISABLE_VERSION_CHECK": "1",
            },
        )
        reason = classify(p.returncode, p.stdout, p.stderr)
        if reason:
            return {"ok": False, "reason": reason}
        if len(p.stdout) > 16384:
            return {"ok": False, "reason": "provider_response_too_large"}
        try:
            return {"ok": True, "data": json.loads(p.stdout)}
        except ValueError:
            return {"ok": True, "data": None}

    def call(self, operation):
        if operation=="auth_status":
            result=self.command([CLI,"auth","status","-o","json"])
            return {"ok":result["ok"],"authenticated":result["ok"],"reason":result.get("reason")}
        if operation == "eligibility":
            # Do not infer account admission from public pricing, credits, Studio
            # creation dates or an undocumented JSON field. Authenticated account
            # evidence must be mapped and tested before this can return true.
            return {
                "ok": True,
                "free_eligible": None,
                "reason": "account_free_admission_contract_unverified",
            }
        if operation == "status":
            result = self.command(
                [CLI, "studio", "get", STUDIO, "--teamspace", TEAMSPACE, "-o", "json"]
            )
            if not result["ok"]:
                return result
            row = result["data"]
            if (
                not isinstance(row, dict)
                or row.get("name") != STUDIO
                or not row.get("id")
            ):
                return {"ok": False, "reason": "studio_identity_unverified"}
            status = str(row.get("status", "")).lower()
            # Only documented terminal sleeping states count as stopped.
            normalized = {
                "stopped": "stopped",
                "running": "running",
                "starting": "starting",
                "stopping": "stopping",
            }.get(status, "unknown")
            return {
                "ok": True,
                "studio_id": str(row["id"]),
                "status": normalized,
                "machine": row.get("machine")
                if isinstance(row.get("machine"), str)
                else None,
                "provider_started_at": None,
            }
        if operation == "start":
            # Billing authorization is enforced by the lifecycle manager, and
            # start is deliberately unavailable until this provider can prove it.
            return {"ok": False, "reason": "account_free_admission_contract_unverified"}
        if operation == "stop":
            result = self.command(
                [CLI, "studio", "stop", STUDIO, "-o", "json"], timeout=25
            )
            return {"ok": result["ok"], "reason": result.get("reason")}
        if operation in {"ssh_ready", "worker_start"}:
            payload = {
                "target": "lightning-node",
                "argv": ["true"]
                if operation == "ssh_ready"
                else ["systemctl", "--user", "start", "personal-ai-worker.service"],
                "privileged": False,
            }
            argv = build_ssh_argv(SSH_TARGET, payload)
            p = self.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=15,
                check=False,
                env={"PATH": "/usr/bin:/bin", "HOME": "/home/opc", "LANG": "C.UTF-8"},
            )
            reason = classify(p.returncode, p.stdout, p.stderr)
            return {"ok": not reason, "ready": not reason, "reason": reason or None}
        return {"ok": False, "reason": "unsupported_provider_operation"}


def serve():
    if (
        os.environ.get("LISTEN_PID") != str(os.getpid())
        or os.environ.get("LISTEN_FDS") != "1"
    ):
        raise RuntimeError("Requires systemd Unix socket activation")
    allowed = {pwd.getpwnam("pai-api").pw_uid, pwd.getpwnam("opc").pw_uid}
    provider = Provider()
    listener = socket.socket(fileno=3)
    listener.settimeout(60)
    while True:
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            return
        with conn:
            conn.settimeout(5)
            _, uid, _ = struct.unpack(
                "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if uid not in allowed:
                continue
            raw = bytearray()
            while len(raw) <= 1024:
                b = conn.recv(1024)
                if not b:
                    break
                raw.extend(b)
            try:
                request = json.loads(raw)
                if (
                    len(raw) > 1024
                    or not isinstance(request, dict)
                    or set(request) != {"operation"}
                ):
                    raise ValueError()
                result = provider.call(request["operation"])
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
                result = {
                    "ok": False,
                    "reason": "provider_operation_failed_or_timed_out",
                }
            try:
                conn.sendall(json.dumps(result).encode())
            except OSError:
                pass
