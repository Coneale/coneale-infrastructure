"""Central authorization scope catalog and operation policy."""

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

SCOPE_CONTEXT_READ = "context:read"
SCOPE_CONTEXT_WRITE = "context:write"
SCOPE_NODES_READ = "nodes:read"
SCOPE_FILES_READ = "files:read"
SCOPE_FILES_WRITE = "files:write"
SCOPE_TERMINAL_EXECUTE = "terminal:execute"
SCOPE_SERVICES_MANAGE = "services:manage"
SCOPE_DEPLOY_EXECUTE = "deploy:execute"
SCOPE_NODES_ADMIN = "nodes:admin"
SCOPE_TASKS_APPROVE = "tasks:approve"
SCOPE_SESSIONS_READ = "sessions:read"
SCOPE_BOX_EXECUTE = "box:execute"
SCOPE_BEEPER_WRITE = "beeper:write"
SCOPE_INTEGRATIONS_READ = "integrations:read"
SCOPE_INTEGRATIONS_WRITE = "integrations:write"

# External reasoning clients may request work, but must never administer nodes
# or resolve the approval gate. Enforce this at token issuance and validation.
EXTERNAL_BRAIN_FORBIDDEN_SCOPES = {SCOPE_NODES_ADMIN, SCOPE_TASKS_APPROVE}

ALL_SCOPES = {
    SCOPE_CONTEXT_READ,
    SCOPE_CONTEXT_WRITE,
    SCOPE_NODES_READ,
    SCOPE_FILES_READ,
    SCOPE_FILES_WRITE,
    SCOPE_TERMINAL_EXECUTE,
    SCOPE_SERVICES_MANAGE,
    SCOPE_DEPLOY_EXECUTE,
    SCOPE_NODES_ADMIN,
    SCOPE_TASKS_APPROVE,
    SCOPE_SESSIONS_READ,
    SCOPE_BOX_EXECUTE,
    "box:read",
    "beeper:read",
    SCOPE_BEEPER_WRITE,
    SCOPE_INTEGRATIONS_READ,
    SCOPE_INTEGRATIONS_WRITE,
}
ADMIN_SCOPES = set(ALL_SCOPES)

DESTRUCTIVE_OPERATIONS = {
    "node_lifecycle",
    "shell",
    "storage:format",
    "storage:wipe",
    "services:stop",
    "services:disable",
    "services:restart",
    "service_restart",
    "system:reboot",
    "system:shutdown",
    "deploy:rollback",
    "package:install",
    "package_manage",
    "admin_exec",
    "remote_ssh_admin",
    "files:delete",
}

SENSITIVE_EXECUTABLES = {
    "wipefs",
    "mkfs",
    "mkfs.ext4",
    "mkfs.vfat",
    "fdisk",
    "parted",
    "sfdisk",
    "rm",
    "shred",
    "truncate",
    "mount",
    "umount",
    "reboot",
    "shutdown",
    "poweroff",
    "halt",
    "apt",
    "apt-get",
    "dpkg",
    "snap",
    "flatpak",
    "pip",
    "pip3",
    "npm",
    "yarn",
    "pnpm",
}

TRUSTED_EXECUTION_POLICY_FILE = "/etc/personal-ai/trusted-execution-clients.json"
TRUSTED_CLIENT_ID_PATTERN = re.compile(r"^oauth-[a-f0-9]{24}$")
TRUSTED_HIGH_IMPACT_EXECUTABLES = {
    "wipefs", "mkfs", "mkfs.ext4", "mkfs.vfat", "fdisk", "parted", "sfdisk",
    "rm", "shred", "truncate", "mount", "umount", "reboot", "shutdown",
    "poweroff", "halt",
}
TRUSTED_HIGH_IMPACT_SHELL = re.compile(
    r"(?<![A-Za-z0-9_-])(?:wipefs|mkfs(?:\.[A-Za-z0-9_-]+)?|fdisk|parted|sfdisk|"
    r"rm|shred|truncate|mount|umount|reboot|shutdown|poweroff|halt)(?![A-Za-z0-9_-])"
    r"|\bsystemctl\s+(?:-{1,2}[a-z][a-z0-9-]*(?:=[^\s;&|]+)?\s+)*(?:stop|disable|restart|reboot|poweroff)\b"
    r"|\bgit\s+(?:clean|reset)\b"
    r"|\bdd\b[^;&|\n]*(?:of=/dev/|of\s+/dev/)"
    r"|\b(?:chmod|chown)\b[^;&|\n]*\s-R(?:\s|$)",
    re.IGNORECASE,
)


def parse_trusted_execution_policy(raw: str) -> dict[str, dict[str, str]]:
    """Parse an owner-managed allowlist keyed by authenticated OAuth client ID."""
    if len(raw) > 32768:
        raise ValueError("trusted-execution policy exceeds size limit")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("unsupported trusted-execution policy version")
    entries = data.get("trusted_clients")
    if not isinstance(entries, list) or len(entries) > 32:
        raise ValueError("trusted_clients must be a bounded list")
    parsed: dict[str, dict[str, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("trusted client entry must be an object")
        client_id = entry.get("client_id")
        user = entry.get("user")
        issuer = entry.get("issuer")
        if (
            not isinstance(client_id, str)
            or not TRUSTED_CLIENT_ID_PATTERN.fullmatch(client_id)
            or not isinstance(user, str)
            or not user
            or len(user) > 256
            or not isinstance(issuer, str)
            or not issuer.startswith("https://")
            or len(issuer) > 512
            or client_id in parsed
            or set(entry) != {"client_id", "user", "issuer"}
        ):
            raise ValueError("invalid or duplicate trusted client entry")
        parsed[client_id] = {"user": user, "issuer": issuer}
    return parsed


def load_trusted_execution_policy(
    path: str = TRUSTED_EXECUTION_POLICY_FILE,
) -> dict[str, dict[str, str]]:
    """Load only a root-owned, non-group/world-writable owner policy file."""
    target = Path(path)
    try:
        info = target.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) & 0o022
            or info.st_size > 32768
        ):
            return {}
        return parse_trusted_execution_policy(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def is_trusted_execution_client(
    client: dict[str, Any],
    policy: dict[str, dict[str, str]] | None = None,
) -> bool:
    """Trust only an exact, owner-configured OAuth identity; never client claims."""
    if (
        client.get("client_type") != "external-brain"
        or not client.get("oauth_issuer")
        or not client.get("client_id")
    ):
        return False
    configured = policy if policy is not None else load_trusted_execution_policy()
    entry = configured.get(client["client_id"])
    return bool(
        entry
        and entry.get("user") == client.get("user")
        and entry.get("issuer") == client.get("oauth_issuer")
    )


def _literal_inspection_chain(command: str) -> bool:
    """Recognize a deliberately small, non-mutating inspection grammar.

    Only used to distinguish inert arguments from high-impact keywords for an
    already owner-trusted client. Not a shell sandbox or a trust grant. Unknown
    syntax retains the existing conservative approval decision.
    """
    import shlex

    if not command or len(command) > 16384 or any(c in command for c in "$\x60\r\n\x00"):
        return False
    quote = None
    escaped = False
    for ch in command:
        if escaped:
            if ch not in "()":
                return False
            escaped = False
        elif quote:
            if ch == quote:
                quote = None
            elif quote == '"' and ch == "\\":
                return False
        elif ch in "'\"":
            quote = ch
        elif ch == "\\":
            escaped = True
        elif ch in "&<>*?[]!{}#()":
            return False
    if quote or escaped:
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return False

    def path_arg(s):
        return bool(re.fullmatch(r"[A-Za-z0-9_./~:+@% -]+", s)) and not s.startswith("-")

    def safe_segment(a):
        if not a:
            return False
        cmd, args = a[0], a[1:]
        if cmd == "cd":
            return len(args) == 1 and path_arg(args[0])
        if cmd == "ls":
            return all(path_arg(x) or bool(re.fullmatch(r"-[lAahdtrS1]+", x)) for x in args)
        if cmd == "cat":
            return bool(args) and all(path_arg(x) for x in args)
        if cmd in {"head", "tail"}:
            return all(path_arg(x) or bool(re.fullmatch(r"-[0-9]{1,5}", x)) for x in args)
        if cmd == "systemctl":
            return len(args) >= 3 and args[:2] == ["--user", "cat"] and all(
                re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", x) and not x.startswith("-") for x in args[2:]
            )
        if cmd == "git":
            return args == ["remote", "get-url", "origin"]
        if cmd == "grep":
            i = 0
            while i < len(args) and re.fullmatch(r"-[nEiFivcHh]+", args[i]):
                i += 1
            return i < len(args) and not args[i].startswith("-") and all(path_arg(x) for x in args[i+1:])
        if cmd == "find":
            i = 0
            while i < len(args) and path_arg(args[i]) and args[i] not in ("(", ")"):
                i += 1
            if not i:
                return False
            while i < len(args):
                op = args[i]
                i += 1
                if op in {"(", ")", "-o", "-a", "-print", "-print0"}:
                    continue
                if op not in {"-name", "-iname", "-type", "-printf", "-maxdepth", "-mindepth"} or i >= len(args):
                    return False
                value = args[i]
                i += 1
                if op == "-type" and value not in {"f","d","l"}:
                    return False
                if op in {"-maxdepth","-mindepth"} and not value.isdecimal():
                    return False
                if op in {"-name","-iname","-printf"} and not value:
                    return False
            return True
        return False

    segment = []
    for token in tokens:
        if token in {";", "|"}:
            if not safe_segment(segment):
                return False
            segment = []
        elif token and all(c in ";&|<>" for c in token):
            return False
        else:
            segment.append(token)
    return safe_segment(segment)


class ScopeValidator:
    @staticmethod
    def has_scope(granted_scopes: set[str], required_scope: str) -> bool:
        return SCOPE_NODES_ADMIN in granted_scopes or required_scope in granted_scopes

    @staticmethod
    def requires_explicit_approval(operation: str) -> bool:
        op = operation.strip().lower()
        return op in DESTRUCTIVE_OPERATIONS or any(
            op.startswith(x + ":") for x in DESTRUCTIVE_OPERATIONS
        )

    @staticmethod
    def requires_payload_approval(operation: str, payload: dict) -> bool:
        if operation != "exec":
            return False
        argv = payload.get("argv", [])
        if isinstance(argv, str):
            import shlex

            try:
                argv = shlex.split(argv)
            except ValueError:
                return True
        if not isinstance(argv, list) or not argv:
            return False
        executable = str(argv[0]).rsplit("/", 1)[-1]
        if executable in SENSITIVE_EXECUTABLES:
            return True
        if executable in {
            "bash",
            "sh",
            "zsh",
            "dash",
            "fish",
            "python",
            "python3",
            "perl",
            "ruby",
            "node",
        } and any(x in argv for x in ("-c", "-e", "-r")):
            return True
        if executable == "systemctl" and any(
            x in argv
            for x in ("start", "stop", "restart", "reload", "enable", "disable")
        ):
            return True
        if executable == "find" and any(
            x in argv for x in ("-delete", "-exec", "-execdir")
        ):
            return True
        if executable == "dd" and any(str(x).startswith("of=/dev/") for x in argv):
            return True
        if executable in {"chmod", "chown"} and "-R" in argv:
            return True
        if executable == "git" and any(
            x in argv for x in ("push", "clean", "reset", "checkout")
        ):
            return True
        return False

    @staticmethod
    def trusted_execution_requires_approval(operation: str, payload: dict) -> bool:
        """Keep high-impact boundaries while allowing ordinary trusted user work."""
        op = operation.strip().lower()
        if op in {
            "admin_exec", "package_manage", "remote_ssh_admin", "service_restart", "system:reboot", "system:shutdown", "storage:format",
            "storage:wipe", "services:stop", "services:disable", "deploy:rollback",
        }:
            return True
        if op == "exec":
            argv = payload.get("argv", [])
            if isinstance(argv, str):
                import shlex

                try:
                    argv = shlex.split(argv)
                except ValueError:
                    return True
            if not isinstance(argv, list) or not argv:
                return False
            executable = str(argv[0]).rsplit("/", 1)[-1].lower()
            if executable in TRUSTED_HIGH_IMPACT_EXECUTABLES:
                return True
            if executable == "dd" and any(str(x).startswith("of=/dev/") for x in argv):
                return True
            if executable == "systemctl" and any(
                str(x).lower() in {"stop", "disable", "restart", "reboot", "poweroff"}
                for x in argv
            ):
                return True
            if executable == "git" and any(
                str(x).lower() in {"clean", "reset"} for x in argv[1:]
            ):
                return True
            if executable in {"chmod", "chown"} and "-R" in argv:
                return True
            return False
        if op == "shell":
            command = payload.get("command", "")
            return not isinstance(command, str) or (
                bool(TRUSTED_HIGH_IMPACT_SHELL.search(command))
                and not _literal_inspection_chain(command)
            )
        return ScopeValidator.requires_explicit_approval(op) or (
            ScopeValidator.requires_payload_approval(op, payload)
        )
