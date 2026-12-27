"""Hardened remote SSH target validation, command policy, and output redaction."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import pwd
import re
import shlex
import stat
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_TARGETS_PATH = Path("/etc/personal-ai/remote-ssh-targets.json")
DEFAULT_TEMP_ACCESS_PATH = Path("/etc/personal-ai/remote-ssh-temporary-access.json")
TARGET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
BARE_EXEC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
ABS_EXEC_RE = re.compile(r"^/[A-Za-z0-9._/+-]+$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,252}$")
POSIX_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")

MAX_ARGV_LEN = 32
MAX_ARG_LEN = 512
MAX_TEMP_ARG_LEN = 4096
MAX_TEMP_COMMAND_LEN = 8192
MIN_TIMEOUT = 1
MAX_TIMEOUT = 110
DEFAULT_TIMEOUT = 30
MAX_OUTPUT_CHARS = 32768

FORBIDDEN_EXECUTABLES = frozenset({
    "sh", "bash", "dash", "zsh", "fish", "ksh", "ash", "csh", "tcsh", "rbash",
    "python", "python2", "python3", "perl", "ruby", "node", "nodejs", "php", "lua",
    "expect", "awk", "gawk", "nawk", "mawk", "env", "xargs",
    "sudo", "su", "pkexec", "doas", "runuser",
    "ssh", "scp", "sftp",
})

SHELL_INJECTION_SUBSTRINGS = (";", "&", "|", "`", "$(", "${", ">(", "<(", "<", ">")

READ_ONLY_SIMPLE_EXECUTABLES = frozenset({
    "lsblk", "findmnt", "df", "du", "uname", "hostname", "id", "whoami",
    "uptime", "date", "stat", "file", "mountpoint", "lscpu", "lsusb", "lspci",
    "free", "vmstat", "iostat", "sar",
})

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_PAI_TOKEN_RE = re.compile(r"\bpai_[A-Za-z0-9._-]{12,}\b")
_BEARER_RE = re.compile(r"(?i)(authorization:\s*bearer\s+|bearer\s+)[A-Za-z0-9._~+/=-]{8,}")


def executable_basename(executable: str) -> str:
    return executable.rsplit("/", 1)[-1].lower()


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_temporary_policy_active(policy: Any, *, now: datetime | None = None) -> bool:
    """Check temporary or explicitly persistent unrestricted SSH trust."""
    if not isinstance(policy, dict) or not policy.get("unrestricted_shell"):
        return False
    if policy.get("policy_mode") == "persistent":
        return not (policy.get("expires_at") or policy.get("unrestricted_expires_at"))
    if policy.get("policy_mode", "temporary") != "temporary":
        return False
    exp = _parse_utc(policy.get("expires_at") or policy.get("unrestricted_expires_at"))
    if exp is None:
        return False
    cur = now or datetime.now(timezone.utc)
    return cur < exp

def load_temporary_access_policy(
    *,
    target_name: str | None,
    node_id: str | None = None,
    client_id: str | None = None,
    user_identity: str | None = None,
    policy_id: str | None = None,
    path: str | Path | None = None,
    enforce_permissions: bool = True,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Load an owner-authorized SSH policy pinned to target and requester."""
    if not isinstance(target_name, str) or not TARGET_NAME_RE.fullmatch(target_name):
        return None
    cfg_path = DEFAULT_TEMP_ACCESS_PATH if path is None else Path(path)
    try:
        st = cfg_path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if enforce_permissions:
        if os.geteuid() == 0 and st.st_uid != 0:
            return None
        if stat.S_IMODE(st.st_mode) & 0o022:
            return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("policies"), dict):
        return None

    cur = now or datetime.now(timezone.utc)
    for pid, entry in data["policies"].items():
        if policy_id and pid != policy_id:
            continue
        if not isinstance(entry, dict) or entry.get("operation", "remote_ssh_admin") != "remote_ssh_admin":
            continue
        if entry.get("target") != target_name:
            continue
        mode = entry.get("policy_mode", "temporary")
        if mode not in ("temporary", "persistent"):
            continue
        if node_id is not None and entry.get("node_id") != node_id:
            continue
        clients = entry.get("allowed_client_ids")
        users = entry.get("allowed_users")
        if mode == "persistent":
            # Permanent shell trust requires every identity pin; no wildcards.
            if not node_id or entry.get("node_id") != node_id:
                continue
            if not isinstance(clients, list) or not clients or client_id not in clients:
                continue
            if not isinstance(users, list) or not users or user_identity not in users:
                continue
            if entry.get("expires_at") or not entry.get("unrestricted_shell"):
                continue
        else:
            exp = _parse_utc(entry.get("expires_at"))
            if exp is None or cur >= exp:
                continue
            if client_id is not None and isinstance(clients, list) and client_id not in clients:
                continue
            if user_identity is not None and isinstance(users, list) and user_identity not in users:
                continue
        return {
            "policy_id": pid,
            "policy_mode": mode,
            "target": entry["target"],
            "node_id": entry.get("node_id"),
            "operation": "remote_ssh_admin",
            "unrestricted_shell": bool(entry.get("unrestricted_shell", False)),
            "skip_per_command_approval": bool(entry.get("skip_per_command_approval", False)),
            "enabled_at": entry.get("enabled_at"),
            "expires_at": entry.get("expires_at"),
            "authorized_by": entry.get("authorized_by", "owner"),
            "reason": entry.get("reason", ""),
        }
    return None

def validate_remote_ssh_request(payload: Any, *, temporary_policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate a structured remote_ssh_admin request (or active temporary shell policy)."""
    if not isinstance(payload, dict):
        raise ValueError("Use a JSON object payload with target and argv")

    target = payload.get("target")
    if not isinstance(target, str) or not TARGET_NAME_RE.fullmatch(target):
        raise ValueError("target must match an enrolled remote SSH target name")

    temp_unrestricted = (
        isinstance(temporary_policy, dict)
        and temporary_policy.get("target") == target
        and is_temporary_policy_active(temporary_policy)
    )
    allowed = {"target", "argv", "command", "privileged", "timeout"} if temp_unrestricted else {"target", "argv", "privileged", "timeout"}
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError(
            "Unsupported remote_ssh_admin fields (caller SSH options/hosts are forbidden): "
            + ", ".join(sorted(unknown))
        )

    privileged = payload.get("privileged", False if ("command" in payload and temp_unrestricted) else True)
    if not isinstance(privileged, bool):
        raise ValueError("privileged must be a boolean")

    timeout = payload.get("timeout", DEFAULT_TIMEOUT)
    if type(timeout) is not int or not (MIN_TIMEOUT <= timeout <= MAX_TIMEOUT):
        raise ValueError(f"timeout must be an integer between {MIN_TIMEOUT} and {MAX_TIMEOUT}")

    if temp_unrestricted:
        has_argv = "argv" in payload
        has_cmd = "command" in payload
        if has_argv == has_cmd:
            raise ValueError("remote_ssh_admin requires exactly one of argv or command")
        if has_cmd:
            command = payload["command"]
            if not isinstance(command, str) or not command.strip() or len(command) > MAX_TEMP_COMMAND_LEN or "\x00" in command:
                raise ValueError(f"command must be a non-empty string up to {MAX_TEMP_COMMAND_LEN} chars")
            return payload
        argv = payload["argv"]
        if not isinstance(argv, list) or not (1 <= len(argv) <= MAX_ARGV_LEN):
            raise ValueError(f"argv must be a list of 1 to {MAX_ARGV_LEN} string arguments")
        for index, arg in enumerate(argv):
            if not isinstance(arg, str) or not arg or len(arg) > MAX_TEMP_ARG_LEN or "\x00" in arg:
                raise ValueError(f"argv[{index}] must be a non-empty string up to {MAX_TEMP_ARG_LEN} chars")
        return payload

    if "target" not in payload or "argv" not in payload:
        raise ValueError("remote_ssh_admin requires target and argv")

    argv = payload["argv"]
    if not isinstance(argv, list) or not (1 <= len(argv) <= MAX_ARGV_LEN):
        raise ValueError(f"argv must be a list of 1 to {MAX_ARGV_LEN} string arguments")

    for index, arg in enumerate(argv):
        if not isinstance(arg, str) or not arg or len(arg) > MAX_ARG_LEN:
            raise ValueError(f"argv[{index}] must be a non-empty string up to {MAX_ARG_LEN} chars")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in arg):
            raise ValueError(f"argv[{index}] contains control characters")
        for token in SHELL_INJECTION_SUBSTRINGS:
            if token in arg:
                raise ValueError(f"Shell operator or substitution {token!r} is forbidden in argv")

    cmd = argv[0]
    if ".." in cmd.split("/"):
        raise ValueError("Path traversal segments are forbidden in argv[0]")
    if not (BARE_EXEC_RE.fullmatch(cmd) or ABS_EXEC_RE.fullmatch(cmd)):
        raise ValueError("argv[0] must be a clean command name or absolute executable path")
    base = executable_basename(cmd)
    if base in FORBIDDEN_EXECUTABLES:
        raise ValueError(f"Executable {base!r} is blocked in remote_ssh_admin; pass the target command directly")

    return payload


def is_read_only_remote_ssh(payload: Any) -> bool:
    """Return True only when payload is a recognized, bounded read-only inspection."""
    try:
        validate_remote_ssh_request(payload)
    except ValueError:
        return False

    argv = payload["argv"]
    base = executable_basename(argv[0])
    args = argv[1:]
    flags = {a for a in args if a.startswith("-")}

    if base in READ_ONLY_SIMPLE_EXECUTABLES:
        return True
    if base == "wipefs":
        mutating_or_extra = {"-a", "--all", "-f", "--force", "-b", "--backup", "-o", "--offset"}
        return bool(flags & {"-n", "--no-act"}) and not bool(flags & mutating_or_extra)
    if base == "blkid":
        return not bool(flags & {"-w", "--write", "-c", "--cache-file"})
    if base == "fdisk":
        return bool(flags & {"-l", "--list"})
    if base == "sfdisk":
        return bool(flags & {"-l", "--list", "-d", "--dump", "-J", "--json"})
    if base == "parted":
        return any(a in {"-l", "--list", "print"} for a in args) and not any(
            a in {"mklabel", "mktable", "mkpart", "rm", "resizepart", "set", "toggle", "name"}
            for a in args
        )
    if base == "systemctl":
        non_flags = [a for a in args if not a.startswith("-")]
        return bool(non_flags) and non_flags[0] in {
            "status", "is-active", "is-enabled", "is-failed", "show", "list-units", "list-unit-files"
        }
    if base == "journalctl":
        blocked_flags = {"--vacuum-size", "--vacuum-time", "--vacuum-files", "--rotate", "--flush", "--sync", "--relinquish-var"}
        return not any(f.split("=", 1)[0] in blocked_flags for f in flags)
    if base == "udevadm":
        non_flags = [a for a in args if not a.startswith("-")]
        return bool(non_flags) and non_flags[0] == "info"
    return False


def _canonical_ssh_host_lookup(host: str, port: int) -> str:
    return host if port == 22 else f"[{host}]:{port}"


def verify_pinned_host_key(host: str, port: int, known_hosts_file: str | Path) -> None:
    """Ensure the remote host already has a pinned host key in known_hosts_file."""
    lookup = _canonical_ssh_host_lookup(host, port)
    proc = subprocess.run(
        ["/usr/bin/ssh-keygen", "-F", lookup, "-f", str(known_hosts_file)],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ValueError(f"Host key is not pinned in {known_hosts_file} for {lookup}")


def _validate_target_entry(name: str, raw: Any, *, verify_files: bool = True) -> dict[str, Any]:
    if not isinstance(name, str) or not TARGET_NAME_RE.fullmatch(name):
        raise ValueError("Invalid target identifier in remote SSH configuration")
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid target configuration for {name}")
    host = raw.get("host")
    remote_user = raw.get("remote_user")
    local_user = raw.get("local_user")
    identity_file = raw.get("identity_file")
    known_hosts_file = raw.get("known_hosts_file")
    port = raw.get("port", 22)
    connect_timeout = raw.get("connect_timeout", 10)
    allow_privileged = raw.get("allow_privileged", True)
    allowed_commands = raw.get("allowed_commands")

    if not isinstance(host, str) or not HOST_RE.fullmatch(host):
        raise ValueError(f"Invalid host for remote SSH target {name}")
    if not isinstance(remote_user, str) or not POSIX_USER_RE.fullmatch(remote_user):
        raise ValueError(f"Invalid remote_user for remote SSH target {name}")
    if not isinstance(local_user, str) or not POSIX_USER_RE.fullmatch(local_user):
        raise ValueError(f"Invalid local_user for remote SSH target {name}")
    if type(port) is not int or not (1 <= port <= 65535):
        raise ValueError(f"Invalid port for remote SSH target {name}")
    if type(connect_timeout) is not int or not (1 <= connect_timeout <= 30):
        raise ValueError(f"Invalid connect_timeout for remote SSH target {name}")
    if not isinstance(allow_privileged, bool):
        raise ValueError(f"Invalid allow_privileged flag for remote SSH target {name}")
    if not isinstance(identity_file, str) or not identity_file.startswith("/"):
        raise ValueError(f"Invalid identity_file path for remote SSH target {name}")
    if not isinstance(known_hosts_file, str) or not known_hosts_file.startswith("/"):
        raise ValueError(f"Invalid known_hosts_file path for remote SSH target {name}")
    if allowed_commands is not None:
        if not isinstance(allowed_commands, list) or not all(
            isinstance(item, str) and BARE_EXEC_RE.fullmatch(item) for item in allowed_commands
        ):
            raise ValueError(f"Invalid allowed_commands list for remote SSH target {name}")

    if verify_files:
        try:
            local_uid = pwd.getpwnam(local_user).pw_uid
        except KeyError as exc:
            raise ValueError(f"Configured local_user {local_user!r} does not exist") from exc

        id_path = Path(identity_file)
        try:
            id_stat = id_path.lstat()
        except OSError as exc:
            raise ValueError(f"Configured SSH identity_file missing for target {name}") from exc
        if not stat.S_ISREG(id_stat.st_mode) or id_stat.st_size <= 0:
            raise ValueError(f"Configured SSH identity_file is invalid for target {name}")
        if stat.S_IMODE(id_stat.st_mode) & 0o077:
            raise ValueError(f"Configured SSH identity_file has overly open permissions for target {name}")
        if id_stat.st_uid not in (0, local_uid):
            raise ValueError(f"Configured SSH identity_file owner mismatch for target {name}")

        kh_path = Path(known_hosts_file)
        try:
            kh_stat = kh_path.lstat()
        except OSError as exc:
            raise ValueError(f"Configured known_hosts_file missing for target {name}") from exc
        if not stat.S_ISREG(kh_stat.st_mode) or (stat.S_IMODE(kh_stat.st_mode) & 0o022):
            raise ValueError(f"Configured known_hosts_file has unsafe permissions for target {name}")
        if kh_stat.st_uid not in (0, local_uid):
            raise ValueError(f"Configured known_hosts_file owner mismatch for target {name}")
        verify_pinned_host_key(host, port, kh_path)

    unrestricted_admin = raw.get("unrestricted_admin", False)
    unrestricted_policy_mode = raw.get("unrestricted_policy_mode", "temporary")
    unrestricted_expires_at = raw.get("unrestricted_expires_at")
    if not isinstance(unrestricted_admin, bool):
        raise ValueError(f"Invalid unrestricted_admin flag for remote SSH target {name}")
    if unrestricted_policy_mode not in ("temporary", "persistent"):
        raise ValueError(f"Invalid unrestricted_policy_mode for target {name}")
    if unrestricted_policy_mode == "persistent" and (not unrestricted_admin or unrestricted_expires_at):
        raise ValueError(f"Invalid persistent unrestricted policy for target {name}")

    return {
        "name": name,
        "host": host,
        "port": port,
        "remote_user": remote_user,
        "local_user": local_user,
        "identity_file": identity_file,
        "known_hosts_file": known_hosts_file,
        "connect_timeout": connect_timeout,
        "allow_privileged": allow_privileged,
        "allowed_commands": [c.lower() for c in allowed_commands] if allowed_commands else None,
        "unrestricted_admin": unrestricted_admin,
        "unrestricted_policy_mode": unrestricted_policy_mode,
        "unrestricted_enabled_at": raw.get("unrestricted_enabled_at"),
        "unrestricted_expires_at": unrestricted_expires_at,
        "unrestricted_policy_note": raw.get("unrestricted_policy_note"),
    }


def load_target_registry(
    path: str | Path = DEFAULT_TARGETS_PATH,
    *,
    enforce_permissions: bool = True,
    verify_files: bool = True,
) -> dict[str, dict[str, Any]]:
    cfg_path = Path(path)
    try:
        st = cfg_path.lstat()
    except OSError as exc:
        raise ValueError(f"Remote SSH target registry is missing: {cfg_path}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Remote SSH target registry must be a regular file")
    if enforce_permissions:
        if os.geteuid() == 0 and st.st_uid != 0:
            raise ValueError("Remote SSH target registry must be owned by root")
        if stat.S_IMODE(st.st_mode) & 0o022:
            raise ValueError("Remote SSH target registry must not be group- or world-writable")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("targets"), dict):
        raise ValueError("Invalid remote SSH target registry format")
    targets: dict[str, dict[str, Any]] = {}
    for name, entry in data["targets"].items():
        targets[name] = _validate_target_entry(name, entry, verify_files=verify_files)
    return targets


def resolve_target(
    target_name: str,
    *,
    path: str | Path = DEFAULT_TARGETS_PATH,
    enforce_permissions: bool = True,
    verify_files: bool = True,
) -> dict[str, Any]:
    targets = load_target_registry(
        path=path,
        enforce_permissions=enforce_permissions,
        verify_files=verify_files,
    )
    if target_name not in targets:
        raise ValueError(f"Unknown or unconfigured remote SSH target: {target_name}")
    return targets[target_name]


def validate_target_command(target_cfg: dict[str, Any], payload: dict[str, Any]) -> None:
    unrestricted = False
    policy_mode = target_cfg.get("unrestricted_policy_mode", "temporary")
    if target_cfg.get("unrestricted_admin") is True:
        if policy_mode == "persistent":
            if target_cfg.get("unrestricted_expires_at"):
                raise ValueError(f"Invalid persistent unrestricted policy for target {target_cfg['name']}")
            unrestricted = True
        elif policy_mode == "temporary":
            exp = _parse_utc(target_cfg.get("unrestricted_expires_at"))
            if exp is None or datetime.now(timezone.utc) >= exp:
                raise ValueError(f"Temporary unrestricted access expired for target {target_cfg['name']}")
            unrestricted = True
        else:
            raise ValueError(f"Invalid unrestricted policy mode for target {target_cfg['name']}")

    temp_policy = (
        {
            "target": target_cfg["name"],
            "unrestricted_shell": True,
            "policy_mode": policy_mode,
            "expires_at": target_cfg.get("unrestricted_expires_at"),
        }
        if unrestricted else None
    )
    validate_remote_ssh_request(payload, temporary_policy=temp_policy)
    privileged = payload.get("privileged", False if ("command" in payload and unrestricted) else True)
    if privileged and not target_cfg.get("allow_privileged", True):
        raise ValueError(f"Privileged commands are disabled for target {target_cfg['name']}")
    if not unrestricted:
        allowed = target_cfg.get("allowed_commands")
        if allowed:
            base = executable_basename(payload["argv"][0])
            if base not in allowed:
                raise ValueError(f"Command {base!r} is not allowlisted for target {target_cfg['name']}")

def build_remote_command(argv: list[str], *, privileged: bool = True) -> str:
    quoted = " ".join(shlex.quote(arg) for arg in argv)
    return f"sudo -n -- {quoted}" if privileged else quoted


def build_ssh_argv(target_cfg: dict[str, Any], payload: dict[str, Any]) -> list[str]:
    """Construct locked-down OpenSSH client arguments for a validated target and payload."""
    validate_target_command(target_cfg, payload)
    if "command" in payload:
        privileged = payload.get("privileged", False)
        shell_cmd = f"bash -lc {shlex.quote(payload['command'])}"
        remote_cmd = f"sudo -n -- {shell_cmd}" if privileged else shell_cmd
    else:
        privileged = payload.get("privileged", True)
        argv = payload["argv"]
        if privileged and executable_basename(argv[0]) == "sudo":
            remote_cmd = " ".join(shlex.quote(arg) for arg in argv)
        else:
            remote_cmd = build_remote_command(argv, privileged=privileged)
    return [
        "/usr/bin/ssh",
        "-F", "/dev/null",
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "PubkeyAuthentication=yes",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", f"UserKnownHostsFile={target_cfg['known_hosts_file']}",
        "-o", "ForwardAgent=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "PermitLocalCommand=no",
        "-o", "ProxyCommand=none",
        "-o", f"ConnectTimeout={int(target_cfg.get('connect_timeout', 10))}",
        "-i", target_cfg["identity_file"],
        "-p", str(int(target_cfg.get("port", 22))),
        "-l", target_cfg["remote_user"],
        "--",
        target_cfg["host"],
        remote_cmd,
    ]


def redact_secrets(text: str, *, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    if not text:
        return ""
    cleaned = _PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    cleaned = _PAI_TOKEN_RE.sub("[REDACTED TOKEN]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + "\n...[truncated]"
    return cleaned


def classify_ssh_failure(returncode: int, stderr: str) -> str:
    """Classify SSH transport, host-key, authentication, sudo, or remote command failures."""
    if returncode == 0:
        return ""
    if 'Studio "' in stderr and "is not running" in stderr:
        return "remote_ssh_studio_stopped"
    low = (stderr or "").lower()
    if returncode == 124:
        return "execution_timeout"
    if returncode == 255:
        if any(marker in low for marker in (
            "host key verification failed",
            "remote host identification has changed",
            "no ed25519 host key is known",
            "no ecdsa host key is known",
            "no rsa host key is known",
            "offending key",
        )):
            return "remote_ssh_host_key_failed"
        if any(marker in low for marker in (
            "permission denied",
            "authentication failed",
            "too many authentication failures",
            "load key",
        )):
            return "remote_ssh_auth_failed"
        return "remote_ssh_network_failed"
    if any(marker in low for marker in (
        "sudo: a password is required",
        "sudo: a terminal is required",
        "is not in the sudoers file",
        "sudo: no askpass program",
    )):
        return "remote_ssh_sudo_denied"
    return "remote_ssh_command_failed"
