#!/opt/personal-ai/.venv/bin/python
"""Single-purpose executor for Telegram-approved control-plane releases.

This process is intentionally the only automatic production maintenance path.
It claims only fresh queued owner_maintenance rows, downloads the exact commit
named in the owner-reviewed task, verifies the fetched Git object, and invokes
the fixed rollback-capable installer. It never executes task-supplied commands.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import posixpath
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any

from control_plane.audit.logger import AuditLogger
from control_plane.owner_maintenance import (
    ACTION, BEEPER_EXECUTOR_ACTION, NATIVE_PROFILE_ACTION, SWAP_OPERATIONS,
    TASKS_ACTION, TARGET, validate_request,
)
from control_plane.storage import get_store

LOG = logging.getLogger("coneale-maintenance-executor")
REPO = "https://github.com/Coneale/coneale-infrastructure.git"
STAGE_ROOT = pathlib.Path("/var/lib/coneale-maintenance/staging")
NATIVE_INPUT_ROOT = pathlib.Path("/run/coneale-native-profile-inputs")
ALLOWED_DEPLOY_SCRIPT = "deployment/oracle/update-owner-controls.sh"
ALLOWED_DEPLOY_SCRIPTS = {
    ACTION: ALLOWED_DEPLOY_SCRIPT,
    BEEPER_EXECUTOR_ACTION: "deployment/oracle/update-beeper-cli-executor.sh",
    NATIVE_PROFILE_ACTION: "deployment/oracle/install-native-worker-profile.py",
}
SWAP_INSTALLER = "deployment/oracle/manage-extension-swap.py"
SWAP_UNIT = "deployment/oracle/coneale-oracle-extension-swap@.service"
INSTALLED_SWAP_INSTALLER = pathlib.Path("/usr/local/libexec/coneale-manage-extension-swap.py")
INSTALLED_SWAP_UNIT = pathlib.Path("/etc/systemd/system/coneale-oracle-extension-swap@.service")
SWAP_STATE_DIRECTORY = pathlib.Path("/var/lib/coneale-maintenance")
POLL_SECONDS = 5
MAX_SECONDS = 900
SCRIPT_PATH = pathlib.Path(__file__)
UNIT_PATH = pathlib.Path("/etc/systemd/system/coneale-maintenance-executor.service")
PI_SSH_KEY = pathlib.Path("/home/opc/.ssh/pai-pi-execution-ed25519")
PI_KNOWN_HOSTS = pathlib.Path("/home/opc/.ssh/known_hosts")
SAFE_INSTALL_FAILURE = re.compile(
    r"CONEALE_DEPLOYMENT_FAILURE phase=([a-zA-Z0-9_-]{1,40}) line=([0-9]{1,6}) status=([0-9]{1,3})"
)
SAFE_NATIVE_FAILURE = re.compile(
    r"CONEALE_NATIVE_FAILURE stage=([a-zA-Z0-9_-]{1,48}) category=([a-zA-Z0-9_-]{1,64}) status=([0-9]{1,3})"
)
SAFE_NATIVE_STAGE = re.compile(r"CONEALE_NATIVE_STAGE stage=([a-zA-Z0-9_-]{1,48})")
SAFE_NATIVE_ROLLBACK = re.compile(
    r"CONEALE_NATIVE_ROLLBACK status=(verified|failed)(?: stage=([a-zA-Z0-9_-]{1,48}))?"
)
SAFE_BEEPER_FAILURE = re.compile(
    r"CONEALE_BEEPER_EXECUTOR_FAILURE phase=([a-z_]{1,40}) status=([0-9]{1,3}) rollback=(verified|failed|not_needed)"
)


class NativeInstallerFailure(RuntimeError):
    """Sanitized native installer failure with explicit rollback evidence."""

    def __init__(self, message: str, *, rollback: str = "unverified",
                 diagnostics: dict[str, str] | None = None):
        super().__init__(message)
        self.rollback_status = rollback
        self.diagnostics = diagnostics or {}


def deployment_failure(stderr: str) -> tuple[str, dict[str, str]]:
    """Extract only fixed, allowlisted, secret-free installer diagnostics."""
    native = None
    native_rollback = None
    beeper_failure = None
    for line in stderr.splitlines():
        beeper_match = SAFE_BEEPER_FAILURE.fullmatch(line.strip())
        if beeper_match:
            beeper_failure = beeper_match.groups()
        rollback_match = SAFE_NATIVE_ROLLBACK.fullmatch(line.strip())
        if rollback_match:
            native_rollback = rollback_match.groups()
        native_match = SAFE_NATIVE_FAILURE.fullmatch(line.strip())
        if native_match:
            native = native_match.groups()
        match = SAFE_INSTALL_FAILURE.fullmatch(line.strip())
        if match:
            phase, line_number, status = match.groups()
            message = f"Deployment failed in phase {phase} at installer line {line_number} (status {status})"
            fields = {"deployment_phase": phase, "installer_line": line_number, "installer_status": status}
            if native:
                step, category, native_status = native
                message += f"; native step {step} failed ({category}, status {native_status})"
                fields.update({"native_failure_stage": step, "native_failure_category": category,
                               "native_failure_status": native_status})
            if native_rollback:
                rollback_status, rollback_stage = native_rollback
                message += "; native profile rollback " + rollback_status
                fields["native_rollback_status"] = rollback_status
                if rollback_stage:
                    fields["native_rollback_stage"] = rollback_stage
            return message, fields
    if beeper_failure:
        phase, status, rollback = beeper_failure
        return (f"Beeper CLI executor deployment failed during {phase} (status {status}); rollback {rollback}",
                {"deployment_phase": "beeper_cli_executor_" + phase,
                 "installer_status": status, "beeper_rollback_status": rollback})
    return "Constrained installer exited with a nonzero status", {}


def validate_archive(tf: Any) -> None:
    """Reject archive traversal while allowing Git's internal source symlinks."""
    seen: set[str] = set()
    for member in tf.getmembers():
        name = member.name.rstrip("/") if member.isdir() else member.name
        path = pathlib.PurePosixPath(name)
        if (
            not name
            or name.startswith("/")
            or path.is_absolute()
            or ".." in path.parts
            or posixpath.normpath(name) != name
            or name in seen
        ):
            raise RuntimeError("Unsafe path or duplicate in release archive")
        seen.add(name)
        if member.issym():
            target = member.linkname
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
            if (
                not target
                or target.startswith("/")
                or pathlib.PurePosixPath(target).is_absolute()
                or resolved == ".."
                or resolved.startswith("../")
                or resolved.startswith("/")
            ):
                raise RuntimeError("Unsafe symbolic link in release archive")
        elif member.islnk():
            raise RuntimeError("Hard links are not allowed in release archives")
        elif not member.isdir() and not member.isfile():
            raise RuntimeError("Special files are not allowed in release archives")


def audit(task: dict[str, Any], operation: str, result: str, details: dict[str, Any]) -> None:
    AuditLogger().log(
        task["client_id"], task["user_identity"], TARGET,
        operation, task["task_id"], "owner_approved", result,
        details=details,
    )


def run_checked(argv: list[str], *, timeout: int, cwd: pathlib.Path | None = None) -> str:
    result = subprocess.run(
        argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout, check=False, text=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
    )
    if result.returncode != 0:
        # Do not store or log arbitrary child output: it can contain secrets.
        raise RuntimeError(f"{pathlib.Path(argv[0]).name} exited with status {result.returncode}")
    return result.stdout.strip()


def require_protected_staging(path: pathlib.Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError("Maintenance staging directory permissions are unsafe")


def stage_release(release: str) -> tuple[pathlib.Path, pathlib.Path, str]:
    if len(release) != 40 or any(ch not in "0123456789abcdef" for ch in release):
        raise ValueError("Approved release is not a full lowercase Git SHA")
    require_protected_staging(STAGE_ROOT)
    stage = pathlib.Path(tempfile.mkdtemp(prefix="release-", dir=STAGE_ROOT))
    repo = stage / "repo"
    repo.mkdir(mode=0o700)
    run_checked(["git", "init", "--quiet", str(repo)], timeout=15)
    run_checked(["git", "-C", str(repo), "remote", "add", "origin", REPO], timeout=15)
    # Only install a commit reachable from the reviewed canonical main branch.
    # The task's exact SHA is then checked against the Git object and archive.
    run_checked(["git", "-C", str(repo), "fetch", "--quiet", "--filter=blob:none", "origin", "refs/heads/main:refs/remotes/origin/main"], timeout=180)
    run_checked(["git", "-C", str(repo), "fetch", "--quiet", "--filter=blob:none", "origin", release], timeout=120)
    fetched = run_checked(["git", "-C", str(repo), "rev-parse", f"{release}^{{commit}}"], timeout=15)
    main_head = run_checked(["git", "-C", str(repo), "rev-parse", "refs/remotes/origin/main^{commit}"], timeout=15)
    if fetched != release:
        raise RuntimeError("Fetched Git object does not match the approved release SHA")
    try:
        run_checked(["git", "-C", str(repo), "merge-base", "--is-ancestor", release, main_head], timeout=15)
    except RuntimeError as exc:
        raise RuntimeError("Approved release is not reachable from canonical main") from exc
    run_checked(["git", "-C", str(repo), "checkout", "--quiet", "--detach", fetched], timeout=30)
    checkout = stage / "source"
    checkout.mkdir(mode=0o700)
    archive = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", fetched],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=False,
    )
    if archive.returncode != 0 or len(archive.stdout) > 32 * 1024 * 1024:
        raise RuntimeError("Reviewed source archive failed validation")
    archive_path = stage / "release.tar"
    archive_path.write_bytes(archive.stdout)
    archive_path.chmod(0o600)
    import io
    import tarfile
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tf:
        validate_archive(tf)
        tf.extractall(checkout, filter="data")
    (checkout / "RELEASE").write_text(release + "\n", encoding="ascii")
    digest = hashlib.sha256(archive.stdout).hexdigest()
    (checkout / "SOURCE_ARCHIVE_SHA256").write_text(digest + "\n", encoding="ascii")
    for required in ALLOWED_DEPLOY_SCRIPTS.values():
        if not (checkout / required).is_file():
            raise RuntimeError("Approved release is missing a fixed deployment installer")
    return checkout, archive_path, digest


def deploy_tasks_via_worker(payload: dict[str, Any]) -> dict[str, str]:
    """Delegate only the fixed, approval-bound artifact flow to the Pi worker.

    The Pi holds the existing GitHub Actions read authorization and SSH deploy
    credential. The owner-approved Oracle executor chooses the exact run, SHA,
    and digest; the fixed Pi script verifies them before invoking the existing
    rollback-capable installer. No requester-provided shell is accepted.
    """
    if not PI_SSH_KEY.is_file() or PI_SSH_KEY.is_symlink() or not PI_KNOWN_HOSTS.is_file():
        raise RuntimeError("Approved deployment worker SSH identity is unavailable")
    key_stat = PI_SSH_KEY.stat()
    if key_stat.st_mode & 0o077:
        raise RuntimeError("Deployment worker SSH identity permissions are unsafe")
    revision = payload["revision"]
    run_id = payload["workflow_run_id"]
    digest = payload["artifact_sha256"]
    # Values are restricted to decimal or lowercase hex by validate_request.
    remote_script = f"""#!/bin/bash
set -Eeuo pipefail
repo=/home/bchbenjamin/projects/hermes-tasks
[[ -d "$repo/.git" ]] || {{ echo 'canonical Tasks checkout is unavailable' >&2; exit 20; }}
git -C "$repo" fetch --quiet origin main
main=$(git -C "$repo" rev-parse refs/remotes/origin/main)
[[ "$main" == '{revision}' ]] || {{ echo 'approved Tasks revision is no longer current main' >&2; exit 21; }}
git -C "$repo" fetch --quiet origin '{revision}'
git -C "$repo" cat-file -e '{revision}^{{commit}}'
script=$(mktemp "${{TMPDIR:-/tmp}}/coneale-tasks-deploy.XXXXXX")
trap 'rm -f "$script"' EXIT
git -C "$repo" show '{revision}:scripts/deploy-oracle.sh' > "$script"
chmod 0700 "$script"
bash "$script" '{run_id}' '{revision}' '{digest}'
"""
    result = subprocess.run(
        [
            "ssh", "-T", "-i", str(PI_SSH_KEY), "-oIdentitiesOnly=yes",
            "-oBatchMode=yes", "-oConnectTimeout=8", "-oStrictHostKeyChecking=yes",
            f"-oUserKnownHostsFile={PI_KNOWN_HOSTS}",
            "bchbenjamin@100.73.46.31", "bash -s",
        ],
        input=remote_script, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=MAX_SECONDS, check=False, text=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
    )
    if result.returncode != 0:
        raise RuntimeError(f"Approved Tasks deployment worker exited with status {result.returncode}")
    marker = "CONEALE_TASKS_DEPLOYMENT_RESULT "
    records = [line[len(marker):] for line in result.stdout.splitlines() if line.startswith(marker)]
    if len(records) != 1:
        raise RuntimeError("Tasks deployment worker did not return one verified result")
    try:
        verified = json.loads(records[0])
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Tasks deployment worker returned invalid verification data") from exc
    if verified != {"verified": True, "revision": revision, "artifact_sha256": digest, "run_id": run_id}:
        raise RuntimeError("Tasks deployment worker verification differs from the approved artifact")
    return {"revision": revision, "artifact_sha256": digest, "workflow_run_id": run_id}


NATIVE_PROFILE_INPUTS = (
    "deployment/oracle/install-native-worker-profile.py",
    "deployment/oracle/worker-only-native-config.py",
    "integrations/hermes/worker-routing.md",
    "integrations/hermes/skills/worker-routing/SKILL.md",
    "integrations/hermes/skills/shared-context/SKILL.md",
    "integrations/hermes/skills/browser-workflow/SKILL.md",
    "pai_mcp/shared_skills/study-notes/SKILL.md",
    "pai_mcp/shared_skills/video-production/SKILL.md",
)


def prepare_native_profile_inputs(checkout: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Make only reviewed, non-secret installer inputs readable by opc.

    Release extraction remains under the root-only staging directory. The
    native installer must run as opc to write the profile, so copy its fixed
    source inputs to a root-owned directory that opc may traverse and read but
    cannot alter. This avoids relaxing permissions on the release checkout.
    """
    NATIVE_INPUT_ROOT.mkdir(mode=0o711, parents=True, exist_ok=True)
    info = NATIVE_INPUT_ROOT.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or info.st_mode & 0o700 != 0o700):
        raise RuntimeError("Native installer handoff directory permissions are unsafe")
    NATIVE_INPUT_ROOT.chmod(0o711)
    root = pathlib.Path(tempfile.mkdtemp(prefix="native-profile-", dir=NATIVE_INPUT_ROOT))
    root.chmod(0o711)
    try:
        for relative in NATIVE_PROFILE_INPUTS:
            source = checkout / relative
            if source.is_symlink() or not source.is_file():
                raise RuntimeError("Approved native profile input is missing or unsafe")
            destination = root / relative
            destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            parent = destination.parent
            while parent != root:
                parent.chmod(0o755)
                parent = parent.parent
            shutil.copyfile(source, destination, follow_symlinks=False)
            destination.chmod(0o644)
        installer = root / NATIVE_PROFILE_INPUTS[0]
        # Root owns the parent and the diagnostic inode. opc may append fixed
        # markers but cannot read, replace, truncate, or unlink the file.
        status_file = root / ".status"
        status_fd = os.open(status_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o200)
        os.close(status_fd)
        if os.geteuid() == 0:
            gateway_user = pwd.getpwnam("opc")
            os.chown(status_file, gateway_user.pw_uid, gateway_user.pw_gid)
            status_file.chmod(0o200)
        else:
            # Unit tests run unprivileged; production executes this helper as
            # root and uses the write-only gateway-owned inode above.
            status_file.chmod(0o600)
        return root, installer, status_file
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def native_launcher_diagnostic(output: str) -> str:
    """Map known systemd/Python launcher failures to fixed safe reason codes."""
    value = output.lower()
    for marker, code in (
        ("transport endpoint is not connected", "transport_endpoint_not_connected"),
        ("connection reset by peer", "connection_reset_by_peer"),
        ("remote peer disconnected", "remote_peer_disconnected"),
        ("failed to connect to bus", "dbus_unavailable"),
        ("connection timed out", "connection_timeout"),
        ("invalid argument", "invalid_argument"),
        ("permission denied", "permission_denied"),
        ("access denied", "access_denied"),
        ("no such file or directory", "path_unavailable"),
        ("resource temporarily unavailable", "resource_unavailable"),
        ("failed with result 'oom-kill'", "unit_oom_kill"),
        ("failed with result 'timeout'", "unit_timeout"),
        ("failed with result 'exit-code'", "unit_exit_code"),
        ("failed with result 'signal'", "unit_signal"),
    ):
        if marker in value:
            return code
    return "unclassified"


def native_launcher_message(output: str, unit: str) -> str:
    """Keep one bounded systemd launcher message after removing sensitive values."""
    candidates = []
    for raw in output.splitlines():
        line = raw.strip()
        if not re.match(r"(?i)^(?:failed to (?:start|create|connect)|systemd-run:)", line):
            continue
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).replace(unit, "<native-unit>")
        line = re.sub(r"(?i)\b(token|secret|password|authorization)(?:[=: ]+)\S+", r"\1=<redacted>", line)
        line = re.sub(r"(?<![A-Za-z0-9])/(?:[^\s:'\"]+/?)+", "<path>", line)
        line = re.sub(r"[^A-Za-z0-9_.,:;()<>=' -]", "?", line)
        if line:
            candidates.append(line[:200])
    return candidates[-1] if candidates else "unavailable"


def install_native_profile(release: str, checkout: pathlib.Path) -> dict[str, str]:
    """Run only the reviewed native profile installer as the gateway owner."""
    readable_root, installer, status_file = prepare_native_profile_inputs(checkout)
    unit = "coneale-native-profile-" + uuid.uuid4().hex
    try:
        result = None
        status_output = ""
        for attempt in range(1, 4):
            # Give each attempt an independent unit name. A disconnected
            # systemd control socket can make StartTransientUnit's response
            # ambiguous, so retry only when the unit has not started and the
            # private status channel is still empty. This prevents duplicate
            # profile writes if the manager accepted the first request.
            unit = "coneale-native-profile-" + uuid.uuid4().hex
            result = subprocess.run(
                [
                "systemd-run",
                "--wait", "--pipe", "--service-type=exec",
                "--unit=" + unit, "--uid=opc",
                "--setenv=HOME=/home/opc", "--setenv=PYTHONDONTWRITEBYTECODE=1",
                "--setenv=PYTHONUNBUFFERED=1",
                "--setenv=XDG_RUNTIME_DIR=/run/user/1000",
                "--setenv=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus",
                "--setenv=CONEALE_NATIVE_STATUS_FILE=" + str(status_file),
                "--property=NoNewPrivileges=yes", "--property=RestrictSUIDSGID=yes",
                "--property=ProtectSystem=full", "--property=ProtectHome=read-only",
                "--property=ReadWritePaths=/home/opc/.hermes-pi " + str(status_file),
                "--property=PrivateTmp=yes", "--property=UMask=0077",
                # The profile check plus Hermes MCP discovery peaks at ~161 MiB
                # on this host. Keep bounded headroom so the verified child
                # processes don't get killed inside a 128 MiB cgroup.
                "--property=MemoryMax=192M", "--property=CPUQuota=30%",
                "--property=RuntimeMaxSec=900", "--property=TimeoutStopSec=15s",
                    "--", "/usr/bin/python3", str(installer), "--apply", "--release", release,
                ],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=MAX_SECONDS + 20, check=False,
                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
            )
            # Capture the fixed-format diagnostic channel before removing
            # staged inputs. The child's stdout may be redirected by systemd.
            try:
                status_output = status_file.read_text(encoding="ascii")
            except (OSError, UnicodeError):
                status_output = ""
            transient_transport_error = (
                result.returncode != 0
                and any(marker in (result.stdout + "\n" + result.stderr).lower() for marker in (
                    "transport endpoint is not connected", "connection reset by peer",
                ))
            )
            if not transient_transport_error or attempt == 3 or status_output.strip():
                break
            state = subprocess.run(
                ["systemctl", "show", unit + ".service",
                 "--property=LoadState", "--property=ExecMainStartTimestamp",
                 "--property=ExecMainPID", "--no-pager"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=8, check=False,
                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
            )
            state_fields = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
            state_text = (state.stdout + "\n" + state.stderr).lower()
            unit_started = (
                state_fields.get("ExecMainStartTimestamp", "") not in {"", "n/a"}
                or state_fields.get("ExecMainPID", "0") not in {"", "0"}
            )
            never_started = not unit_started and (
                (state.returncode == 0 and state_fields.get("LoadState") in {"loaded", "not-found"})
                # The same disconnected user-manager transport can also make
                # the read-only unit query unavailable. systemd-run's explicit
                # "failed to start" response plus an empty child marker proves
                # this launch did not reach the installer entry point.
                or (state.returncode != 0 and any(marker in state_text for marker in (
                    "transport endpoint is not connected", "remote peer disconnected",
                    "connection reset by peer",
                )))
            )
            if not never_started:
                break
            LOG.warning(json.dumps({"event": "native_profile_launcher_retry", "attempt": attempt,
                                    "category": "transport_endpoint_not_connected"}))
            time.sleep(0.5 * attempt)
        assert result is not None
    except (OSError, subprocess.TimeoutExpired) as exc:
        # Persist only a stable category, never the full exception/path.
        category = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "spawn_or_access_error"
        raise NativeInstallerFailure(
            f"Native profile installer {category}", rollback="unverified",
            diagnostics={"native_failure_stage": "user_manager_start",
                         "native_failure_category": category,
                         "native_failure_status": "124" if category == "timeout" else "127"},
        ) from None
    finally:
        shutil.rmtree(readable_root, ignore_errors=True)
    output = status_output + "\n" + result.stdout + "\n" + result.stderr
    if result.returncode != 0:
        stages = [match.group(1) for line in output.splitlines()
                  if (match := SAFE_NATIVE_STAGE.fullmatch(line.strip()))]
        last_stage = stages[-1] if stages else None
        failure = next((SAFE_NATIVE_FAILURE.fullmatch(line.strip()) for line in output.splitlines()
                        if SAFE_NATIVE_FAILURE.fullmatch(line.strip())), None)
        rollback = next((SAFE_NATIVE_ROLLBACK.fullmatch(line.strip()) for line in output.splitlines()
                         if SAFE_NATIVE_ROLLBACK.fullmatch(line.strip())), None)
        if failure:
            stage, category, status = failure.groups()
            suffix = f"; rollback {rollback.group(1)}" if rollback else ""
            raise NativeInstallerFailure(
                f"Native profile installation failed at {stage} ({category}, status {status}){suffix}",
                rollback=rollback.group(1) if rollback else "unverified",
                diagnostics={"native_failure_stage": stage, "native_failure_category": category,
                             "native_failure_status": status,
                             **({"native_rollback_status": rollback.group(1)} if rollback else {})},
            )
        # Retain the failed transient unit long enough to read systemd's
        # structured result. Raw stderr can contain local paths or profile
        # data, so persist only the allowlisted result/code/status fields.
        unit_state = subprocess.run(
            ["systemctl", "show", unit + ".service",
             "--property=Result", "--property=ExecMainCode", "--property=ExecMainStatus",
             "--property=StatusErrno", "--property=ActiveState", "--property=SubState", "--no-pager"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=8, check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
        )
        fields = {}
        if unit_state.returncode == 0:
            fields = dict(line.split("=", 1) for line in unit_state.stdout.splitlines()
                          if "=" in line)
        allowed_results = {"success", "resources", "protocol", "timeout", "exit-code", "signal",
                           "core-dump", "watchdog", "start-limit-hit", "oom-kill"}
        unit_result = fields.get("Result", "unknown")
        if unit_result not in allowed_results:
            unit_result = "unknown"
        systemd_result = unit_result
        child_output = result.stdout + "\n" + result.stderr
        child_exception = None
        child_module = None
        if "Traceback (most recent call last)" in child_output:
            exception = re.search(
                r"(?m)^([A-Za-z_][A-Za-z0-9_.]*)(?::|$)", child_output.splitlines()[-1]
                if child_output.splitlines() else "",
            )
            if exception:
                child_exception = exception.group(1).rsplit(".", 1)[-1]
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,47}", child_exception):
                    child_exception = "Other"
        module = re.search(r"No module named ['\"]([A-Za-z0-9_.-]{1,80})['\"]", child_output)
        if module:
            child_module = module.group(1).replace(".", "_").replace("-", "_")
            child_module = re.sub(r"[^A-Za-z0-9_]", "_", child_module)[:80]
        # systemd-run can return a non-zero child status while Result=success,
        # and Python's early launcher errors do not contain a traceback or our
        # in-script marker. Classify only a small set of fixed, non-sensitive
        # diagnostics before falling back to the generic category. Never save
        # or return the raw child output.
        child_diagnostic = None
        if child_module:
            child_diagnostic = "python_module_missing"
            systemd_result = child_diagnostic
        elif "failed to connect to bus" in child_output.lower():
            child_diagnostic = "user_manager_unavailable"
            systemd_result = child_diagnostic
        elif "failed to start transient service" in child_output.lower() or "failed to create transient" in child_output.lower():
            child_diagnostic = "transient_start_failed"
            systemd_result = child_diagnostic
        elif re.search(r"(?i)can't open file|cannot open file", child_output):
            child_diagnostic = "child_script_unavailable"
            systemd_result = child_diagnostic
        elif re.search(r"(?i)permission denied", child_output):
            child_diagnostic = "child_permission_denied"
            systemd_result = child_diagnostic
        elif re.search(r"(?i)no such file or directory", child_output):
            child_diagnostic = "child_path_unavailable"
            systemd_result = child_diagnostic
        elif child_exception:
            child_diagnostic = "python_child_exception"
            systemd_result = child_diagnostic
        elif result.stdout.strip() or result.stderr.strip():
            child_diagnostic = "child_output_unclassified"
            if systemd_result in {"success", "unknown"}:
                systemd_result = child_diagnostic
        elif systemd_result == "success" and result.returncode != 0:
            child_diagnostic = "child_exit_without_diagnostic"
            systemd_result = child_diagnostic
        if systemd_result == "unknown":
            stderr = child_output.lower()
            for text, category in (
                ("failed to connect to bus", "user_manager_unavailable"),
                ("failed to start transient service", "transient_start_failed"),
                ("failed to create transient", "transient_start_failed"),
                ("permission denied", "permission_denied"),
                ("no such file or directory", "missing_executable_or_input"),
                ("already exists", "unit_name_conflict"),
                ("timed out", "timeout"),
            ):
                if text in stderr:
                    systemd_result = category
                    break
        raw_code = fields.get("ExecMainCode", "0")
        main_code = raw_code if raw_code in {"0", "1", "2"} else "0"
        raw_status = fields.get("ExecMainStatus", "0")
        main_status = raw_status if raw_status.isdigit() and int(raw_status) <= 255 else "0"
        if main_status == "0":
            main_status = str(result.returncode) if 0 < result.returncode <= 255 else "0"
        if systemd_result == "success" and main_status != "0":
            systemd_result = "child_exit_without_diagnostic"
        elif systemd_result == "unknown" and not last_stage:
            systemd_result = "child_exit_before_stage_marker"
        subprocess.run(
            ["systemctl", "reset-failed", unit + ".service"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
        )
        diagnostics = {
            "native_failure_stage": "user_manager_unit",
            "native_failure_category": systemd_result,
            "native_failure_status": main_status,
            "native_failure_systemd_code": main_code,
            "native_failure_output_captured": "yes" if child_output.strip() else "no",
            "native_failure_marker_captured": "yes" if (last_stage or failure) else "no",
            **({"native_failure_last_stage": last_stage} if last_stage else {}),
            **({"native_failure_module": child_module} if child_module else {}),
            **({"native_failure_exception": child_exception} if child_exception else {}),
            **({"native_failure_diagnostic": child_diagnostic} if child_diagnostic else {}),
        }
        if child_diagnostic == "transient_start_failed":
            diagnostics.update({
                "native_failure_operation": "systemd-run-uid-system-unit",
                "native_failure_unit": unit,
                "native_failure_unit_result": unit_result,
                "native_failure_active_state": fields.get("ActiveState", "unknown")
                if fields.get("ActiveState") in {"active", "inactive", "failed", "activating", "deactivating"}
                else "unknown",
                "native_failure_substate": fields.get("SubState", "unknown")
                if fields.get("SubState") in {"dead", "failed", "running", "start", "stop", "exited", "auto-restart"}
                else "unknown",
                "native_failure_status_errno": fields.get("StatusErrno", "0")
                if fields.get("StatusErrno", "0").isdigit() else "0",
                "native_failure_launcher_reason": native_launcher_diagnostic(child_output),
                "native_failure_launcher_message": native_launcher_message(child_output, unit),
            })
        raise NativeInstallerFailure(
            f"Native profile user-manager unit {unit} exited before emitting a safe failure marker "
            f"(systemd {systemd_result}, stage {last_stage or 'unknown'}, main status {main_status})",
            rollback="unverified",
            diagnostics=diagnostics,
        )
    marker = f"CONEALE_NATIVE_PROFILE status=installed release={release} "
    records = [line for line in result.stdout.splitlines() if line.startswith(marker)]
    if len(records) != 1 or records[0] not in {
        marker + "gateway=active", marker + "gateway=stopped",
    }:
        raise NativeInstallerFailure(
            "Native profile installer did not return verified completion evidence",
            rollback="unverified",
            diagnostics={"native_failure_stage": "completion_evidence",
                         "native_failure_category": "missing_marker", "native_failure_status": "1"},
        )
    subprocess.run(
        ["systemctl", "reset-failed", unit + ".service"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=8, check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
    )
    return {"release": release, "gateway": records[0].rsplit("=", 1)[-1]}


def execute(task: dict[str, Any]) -> None:
    task_id = task["task_id"]
    phase = "artifact-verification"
    diagnostic = {}
    exit_code = 1
    rollback = "not-needed"
    beeper_executor_sha256 = None
    try:
        payload = validate_request(task.get("target_node"), task.get("payload"))
        if (
            task.get("operation") != "owner_maintenance"
            or task.get("status") != "running"
            or task.get("approved") is not True
            or task.get("requires_approval") is not True
            or task.get("required_scope") != "deploy:execute"
            or not task.get("claimed_at")
        ):
            raise RuntimeError("Maintenance task is not in the approved running state")
        if payload["action"] == TASKS_ACTION:
            phase = "coneale-tasks-artifact-deployment"
            verification_result = deploy_tasks_via_worker(payload)
            verification = (
                f"Coneale Tasks revision {verification_result['revision']} installed; "
                "artifact SHA-256 matched; SQLite backup, OAuth discovery, MCP challenge, "
                "revision and database integrity checks passed."
            )
            if not get_store().finish_task(task_id, {"returncode": 0, "verification": verification}):
                raise RuntimeError("Could not record Coneale Tasks deployment completion")
            audit(task, "coneale_tasks_deployment_completed", "completed", verification_result)
            LOG.info(json.dumps({"event": "coneale_tasks_deployment_completed", "task_id": task_id, **verification_result}))
            return

        release = payload["release"]
        stage, archive_path, archive_sha256 = stage_release(release)
        if payload["action"] in SWAP_OPERATIONS:
            phase = "oracle-extension-swap"
            for relative, installed in ((SWAP_INSTALLER, INSTALLED_SWAP_INSTALLER), (SWAP_UNIT, INSTALLED_SWAP_UNIT)):
                reviewed = stage / relative
                if (not reviewed.is_file() or reviewed.is_symlink()
                        or not installed.is_file() or installed.is_symlink()
                        or installed.read_bytes() != reviewed.read_bytes()):
                    raise RuntimeError("Installed Oracle swap service or installer differs from the approved release")
            operation = SWAP_OPERATIONS[payload["action"]]
            require_protected_staging(SWAP_STATE_DIRECTORY)
            receipt = SWAP_STATE_DIRECTORY / f"swap-{operation}.json"
            receipt.unlink(missing_ok=True)
            unit = f"coneale-oracle-extension-swap@{operation}.service"
            try:
                run_checked(["systemctl", "start", unit], timeout=330)
            except (RuntimeError, subprocess.TimeoutExpired):
                status = run_checked(["systemctl", "show", unit, "--property=Result", "--value"], timeout=8)
                if status in {"exit-code", "timeout", "resources", "signal", "oom-kill", "start-limit-hit"}:
                    raise RuntimeError(f"Oracle swap unit failed with systemd result {status}") from None
                raise RuntimeError("Oracle swap unit did not report a terminal result") from None
            meta = receipt.lstat()
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o077:
                raise RuntimeError("Oracle swap unit receipt permissions are unsafe")
            evidence = json.loads(receipt.read_text(encoding="ascii"))
            expected = {"active", "already-active"} if operation == "activate" else {"inactive", "already-inactive"}
            if evidence.get("state") not in expected:
                raise RuntimeError("Oracle swap maintenance did not report the expected state")
            verified = {"state": evidence["state"]}
            if operation == "activate":
                for key in ("swap_kib", "priority"):
                    if type(evidence.get(key)) is not int:
                        raise RuntimeError("Oracle swap maintenance did not report capacity and priority")
                    verified[key] = evidence[key]
            if not get_store().finish_task(task_id, {"returncode": 0, "swap": verified}):
                raise RuntimeError("Could not record Oracle swap maintenance completion")
            audit(task, "oracle_extension_swap_completed", "completed", {
                "release": release, "source_archive_sha256": archive_sha256, **verified,
            })
            return
        installer = stage / ALLOWED_DEPLOY_SCRIPTS[payload["action"]]
        if payload["action"] == NATIVE_PROFILE_ACTION:
            phase = "native-profile-installation"
            installed = install_native_profile(release, stage)
            verification = (
                f"Native profile from release {release} installed; gateway {installed['gateway']}; "
                "Telegram settings, required MCP tool discovery, and rollback behavior verified by installer."
            )
            if not get_store().finish_task(task_id, {"returncode": 0, "verification": verification}):
                raise RuntimeError("Could not record native profile installation completion")
            audit(task, "native_profile_installation_completed", "completed", {
                "release": release, "source_archive_sha256": archive_sha256, "gateway": installed["gateway"],
            })
            LOG.info(json.dumps({"event": "native_profile_installation_completed", "task_id": task_id,
                                 "release": release, "gateway": installed["gateway"]}))
            return
        # The installer independently verifies the running approved task,
        # exact payload and SHA before making changes. No SHA prompt or shell
        # command from the requester is accepted.
        phase = "installer"
        rollback = "unverified"
        result = subprocess.run(
            ["bash", str(installer), str(stage), "--approved-task-id", task_id],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=MAX_SECONDS, check=False,
            env={
                "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
                "LANG": "C.UTF-8", "CONEALE_APPROVED_TASK_ID": task_id,
                "CONEALE_APPROVED_RELEASE": release,
                "CONEALE_APPROVED_ARCHIVE_SHA256": archive_sha256,
                "CONEALE_APPROVED_ARCHIVE_PATH": str(archive_path),
            },
        )
        if result.returncode != 0:
            exit_code = result.returncode
            message, diagnostic = deployment_failure(result.stderr)
            if any(line.startswith("Rollback restored previous files and verified")
                   for line in result.stderr.splitlines()):
                rollback = "verified"
            if diagnostic.get("native_rollback_status") in {"verified", "failed"}:
                rollback = diagnostic["native_rollback_status"]
            if diagnostic.get("beeper_rollback_status") in {"verified", "failed"}:
                rollback = diagnostic["beeper_rollback_status"]
            elif diagnostic.get("beeper_rollback_status") == "not_needed":
                rollback = "not-needed"
            if diagnostic:
                raise RuntimeError(message)
            raise RuntimeError(f"Constrained installer exited with status {result.returncode}")
        if payload["action"] == BEEPER_EXECUTOR_ACTION:
            marker = "CONEALE_BEEPER_EXECUTOR_DEPLOYED "
            records = [line[len(marker):] for line in result.stdout.splitlines() if line.startswith(marker)]
            try:
                deployed = json.loads(records[0]) if len(records) == 1 else {}
            except (TypeError, ValueError):
                deployed = {}
            expected = {"verified": True, "release": release, "sha256": deployed.get("sha256"),
                        "probe": "get_accounts"}
            if (deployed != expected or not isinstance(expected["sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", expected["sha256"])):
                raise RuntimeError("Beeper executor installer did not return verified deployment evidence")
            beeper_executor_sha256 = expected["sha256"]
            verification = (f"Beeper CLI executor from release {release} installed on the Oracle Beeper VM; "
                            "file checksum and read-only authenticated account-list probe passed; previous executor backed up.")
        else:
            phase = "post-deployment-health"
            health = run_checked(["curl", "--noproxy", "*", "-fsS", "--max-time", "5", "http://127.0.0.1:8000/health"], timeout=8)
            if not health or "ok" not in health.lower():
                raise RuntimeError("Personal AI API post-deployment health probe failed")
            verification = f"Release {release} installed; API health passed; rollback backup created by installer."
        outcome = {"returncode": 0, "verification": verification}
        if beeper_executor_sha256:
            outcome["beeper_executor_sha256"] = beeper_executor_sha256
        if "CONEALE_NATIVE_PROFILE status=owner_install_required" in result.stdout.splitlines():
            outcome["native_profile_status"] = "owner_install_required"
            outcome["verification"] += " Native profile requires separate owner installation."
        if not get_store().finish_task(task_id, outcome):
            raise RuntimeError("Could not record deployment completion")
        audit(task, "maintenance_executor_completed", "completed", {
            "release": release, "source_archive_sha256": archive_sha256,
            **({"beeper_executor_sha256": beeper_executor_sha256} if beeper_executor_sha256 else {}),
        })
        LOG.info(json.dumps({"event": "maintenance_completed", "task_id": task_id, "release": release}))
    except Exception as exc:
        rollback = getattr(exc, "rollback_status", rollback)
        diagnostic.update(getattr(exc, "diagnostics", {}))
        message = str(exc)
        # Child output is never persisted. Only the installer's strict
        # fixed-format failure record may add phase/line/status context.
        safe_error = f"{type(exc).__name__}: {message[:180]}"
        outcome = {"returncode": exit_code, "failure_category": "maintenance",
                   "deployment_phase": diagnostic.get("deployment_phase", phase),
                   "rollback": rollback,
                   **{key: value for key, value in diagnostic.items()
                      if key.startswith(("native_failure_", "native_rollback_")) or key == "beeper_rollback_status"}}
        get_store().finish_task(task_id, outcome, error=safe_error)
        audit(task, "maintenance_executor_failed", "failed", {
            "release": str((task.get("payload") or {}).get("release", (task.get("payload") or {}).get("revision", "")))[:40],
            "error_type": type(exc).__name__,
        })
        failure_log = {"event": "maintenance_failed", "task_id": task_id, "error_type": type(exc).__name__}
        for key, value in diagnostic.items():
            if key in {"deployment_phase", "installer_line", "installer_status",
                       "native_failure_stage", "native_failure_category", "native_failure_status"}:
                failure_log[key] = value
            elif key.startswith("native_rollback_"):
                failure_log[key] = value
            elif key == "beeper_rollback_status":
                failure_log[key] = value
        LOG.error(json.dumps(failure_log))
    finally:
        # Each stage path is created under the root-owned dedicated directory.
        for path in STAGE_ROOT.glob("release-*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    loaded_mtime = SCRIPT_PATH.stat().st_mtime_ns
    loaded_unit_mtime = UNIT_PATH.stat().st_mtime_ns
    store = get_store()
    for interrupted in store.fail_interrupted_maintenance():
        audit(interrupted, "maintenance_executor_interrupted", "failed", {"replayed": False})
        LOG.error(json.dumps({"event": "maintenance_interrupted_no_replay", "task_id": interrupted["task_id"]}))
    while True:
        for expired in store.expire_approved_maintenance():
            audit(expired, "maintenance_executor_expired", "expired", {"executed": False})
            LOG.info(json.dumps({"event": "maintenance_expired_before_claim", "task_id": expired["task_id"]}))
        task = store.claim_approved_maintenance()
        if task is None:
            time.sleep(POLL_SECONDS)
            continue
        audit(task, "maintenance_executor_claimed", "running", {
            "release": str((task.get("payload") or {}).get("release", (task.get("payload") or {}).get("revision", "")))[:40],
        })
        execute(task)
        # A deployment can change this unit's filesystem sandbox as well as
        # its Python source. Re-exec applies code changes only; it cannot
        # replace the current mount namespace. Request a non-blocking restart
        # after the task outcome is durable so systemd creates a fresh sandbox.
        current_unit_mtime = UNIT_PATH.stat().st_mtime_ns
        if current_unit_mtime != loaded_unit_mtime:
            restart = subprocess.run(
                ["systemctl", "--no-block", "restart", "coneale-maintenance-executor.service"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=8, check=False,
                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"},
            )
            if restart.returncode == 0:
                LOG.info(json.dumps({"event": "maintenance_executor_sandbox_restart_requested"}))
                os._exit(0)
            LOG.error(json.dumps({"event": "maintenance_executor_sandbox_restart_failed", "status": restart.returncode}))
        # Re-exec only after recording the task outcome, so updated Python code
        # takes effect without stopping the executor mid-transaction.
        if SCRIPT_PATH.stat().st_mtime_ns != loaded_mtime:
            os.execv(sys.executable, [sys.executable, str(SCRIPT_PATH)])


if __name__ == "__main__":
    main()
