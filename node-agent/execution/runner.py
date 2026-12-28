"""Unprivileged execution engine for managed nodes."""

from __future__ import annotations

import os
import re
import selectors
import shlex
import signal
import subprocess
import threading
import time
from typing import Any, Callable

from control_plane.authorization.scopes import ScopeValidator
from control_plane.config import default_task_timeout_seconds, max_task_timeout_seconds


class TaskRunner:
    MAX_TIMEOUT = 3600
    DEFAULT_TIMEOUT = 300
    MAX_OUTPUT = 131072
    PRIVILEGE_ESCALATORS = {"sudo", "su", "pkexec", "doas", "runuser"}

    def __init__(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise RuntimeError("Node Agent must never run as root")
        self.execution_helper = os.environ.get("PAI_EXECUTION_HELPER", "")
        self.require_user_helper = (
            os.environ.get("PAI_NODE_AGENT_REQUIRE_USER_HELPER", "false").lower()
            == "true"
        )

    @staticmethod
    def _decode_output(buffer: bytearray, truncated: bool) -> str:
        text = bytes(buffer).decode("utf-8", errors="replace")
        return text + ("\n...[output truncated]" if truncated else "")

    @staticmethod
    def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def _run(
        self,
        argv: list[str],
        timeout: int,
        privileged: bool = False,
        *,
        on_output: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if self.execution_helper:
            command = ["/usr/bin/sudo", "-n", self.execution_helper, *(argv if privileged else ["user-exec", "--", *argv])]
        elif self.require_user_helper or privileged:
            return {
                "error": "Required user execution helper is not configured",
                "returncode": 126,
            }
        else:
            command = argv

        max_timeout = max(self.MAX_TIMEOUT, max_task_timeout_seconds())
        effective_timeout = min(max(int(timeout), 1), max_timeout)
        process = None
        selector = selectors.DefaultSelector()
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        truncated = {"stdout": False, "stderr": False}
        timed_out = False
        cancelled = False
        try:
            process = subprocess.Popen(
                command,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                close_fds=True,
                start_new_session=True,
            )
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            deadline = time.monotonic() + effective_timeout

            while selector.get_map():
                if cancel_event and cancel_event.is_set():
                    cancelled = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                for key, _ in selector.select(min(remaining, 0.2)):
                    chunk = os.read(key.fd, 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    name = key.data
                    room = self.MAX_OUTPUT - len(buffers[name])
                    if room > 0:
                        buffers[name].extend(chunk[:room])
                    if len(chunk) > room:
                        truncated[name] = True
                    if on_output:
                        try:
                            on_output(name, chunk.decode("utf-8", errors="replace"))
                        except Exception:
                            pass

            if not timed_out and not cancelled:
                while process.poll() is None:
                    if cancel_event and cancel_event.is_set():
                        cancelled = True
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        process.wait(timeout=min(remaining, 0.2))
                    except subprocess.TimeoutExpired:
                        continue
            if cancelled:
                self._terminate_process_group(process)
                return {
                    "status": "cancelled",
                    "cancelled": True,
                    "stdout": self._decode_output(buffers["stdout"], truncated["stdout"]),
                    "stderr": self._decode_output(buffers["stderr"], truncated["stderr"]),
                    "error": "Task cancelled during execution",
                    "returncode": process.returncode if process.returncode is not None else -15,
                }
            if timed_out:
                self._terminate_process_group(process)
                return {
                    "status": "timed_out",
                    "timed_out": True,
                    "stdout": self._decode_output(
                        buffers["stdout"], truncated["stdout"]
                    ),
                    "stderr": self._decode_output(
                        buffers["stderr"], truncated["stderr"]
                    ),
                    "error": f"Execution timed out after {effective_timeout}s",
                    "returncode": 124,
                }
            return {
                "stdout": self._decode_output(buffers["stdout"], truncated["stdout"]),
                "stderr": self._decode_output(buffers["stderr"], truncated["stderr"]),
                "returncode": process.returncode,
            }
        except FileNotFoundError:
            return {"error": f"Executable not found: {command[0]}", "returncode": 127}
        except Exception as exc:
            if process and process.poll() is None:
                self._terminate_process_group(process)
            return {"error": f"{type(exc).__name__}: {exc}", "returncode": 1}
        finally:
            selector.close()
            if process:
                for stream in (process.stdout, process.stderr):
                    if stream and not stream.closed:
                        stream.close()

    def run_command(
        self,
        argv: list[str] | str,
        timeout: int | None = None,
        approved: bool = False,
        trusted_execution: bool = False,
        *,
        on_output: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if isinstance(argv, str):
            try:
                argv = shlex.split(argv)
            except ValueError as exc:
                return {"error": f"Invalid command syntax: {exc}", "returncode": 2}
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(x, str) for x in argv)
        ):
            return {
                "error": "argv must be a non-empty array of strings",
                "returncode": 2,
            }
        if len(argv) > 128 or sum(map(len, argv)) > 16384:
            return {"error": "Command arguments exceed limits", "returncode": 2}
        if any(
            str(arg).rsplit("/", 1)[-1] in self.PRIVILEGE_ESCALATORS for arg in argv
        ):
            return {
                "error": "Direct privilege escalation is blocked; use an approved Personal AI system operation",
                "returncode": 1,
            }
        if argv[0].rsplit("/", 1)[-1] in {"bash", "sh", "zsh", "dash"} and re.search(
            r"\b(sudo|su|pkexec|doas|runuser)\b", " ".join(argv[1:])
        ):
            return {
                "error": "Direct privilege escalation is blocked; use an approved Personal AI system operation",
                "returncode": 1,
            }
        if (
            ScopeValidator.requires_payload_approval("exec", {"argv": argv})
            and not approved
            and not trusted_execution
        ):
            return {
                "error": "Sensitive command rejected without explicit approval",
                "returncode": 1,
            }
        effective = default_task_timeout_seconds() if timeout is None else timeout
        return self._run(argv, effective, on_output=on_output, cancel_event=cancel_event)

    def run_shell(
        self,
        command: str,
        approved: bool,
        timeout: int | None = None,
        trusted_execution: bool = False,
        *,
        on_output: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        if not approved and not trusted_execution:
            return {
                "error": "Shell execution requires explicit approval",
                "returncode": 126,
            }
        if not isinstance(command, str) or not command.strip() or len(command) > 16384:
            return {"error": "Invalid shell command", "returncode": 2}
        if re.search(r"\b(sudo|su|pkexec|doas|runuser)\b", command):
            return {
                "error": "Direct privilege escalation is blocked; use an approved Personal AI system operation",
                "returncode": 1,
            }
        effective = default_task_timeout_seconds() if timeout is None else timeout
        return self._run(["/bin/bash", "-lc", command], effective, on_output=on_output, cancel_event=cancel_event)

    def execute(
        self,
        task: dict[str, Any],
        *,
        on_output: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        op = task.get("operation")
        payload = task.get("payload") or {}
        timeout = task.get("timeout_seconds") or payload.get("timeout") or default_task_timeout_seconds()
        if op == "file_transfer":
            import json
            # Fixed controller executes in the workspace owner context using the existing helper.
            launcher = "import os,sys; p=os.path.expanduser('~/.local/bin/coneale-transfer'); os.execv('/usr/bin/python3',['/usr/bin/python3',p,sys.argv[1]])"
            return self._run(["/usr/bin/python3", "-c", launcher, json.dumps(payload)],
                             min(timeout, 120), on_output=on_output, cancel_event=cancel_event)
        if op == "exec":
            return self.run_command(
                payload.get("argv"),
                timeout,
                bool(task.get("approved")),
                bool(task.get("trusted_execution")),
                on_output=on_output,
                cancel_event=cancel_event,
            )
        if op == "shell":
            return self.run_shell(
                payload.get("command", ""),
                bool(task.get("approved")),
                timeout,
                bool(task.get("trusted_execution")),
                on_output=on_output,
                cancel_event=cancel_event,
            )
        if op in {"admin_exec", "package_manage", "remote_ssh_admin"}:
            from control_plane.worker_admin import validate_operation

            is_temp_ssh = op == "remote_ssh_admin" and bool(task.get("temporary_policy_id"))
            if not is_temp_ssh and (task.get("approved") is not True or not task.get("requires_approval")):
                return {
                    "error": f"{op} requires independent owner approval",
                    "failure_reason": "approval_required",
                    "returncode": 126,
                }
            temp_policy = None
            if is_temp_ssh and isinstance(payload, dict):
                temp_policy = {"target": payload.get("target"), "unrestricted_shell": True, "expires_at": "9999-12-31T23:59:59+00:00"}
            try:
                validate_operation(op, payload, temporary_policy=temp_policy)
            except ValueError as exc:
                return {
                    "error": str(exc),
                    "failure_reason": (
                        "remote_ssh_invalid_command"
                        if op == "remote_ssh_admin"
                        else "invalid_request"
                    ),
                    "returncode": 2,
                }
            ticket = task.get("worker_admin_ticket")
            if not isinstance(ticket, str) or not ticket:
                return {
                    "error": "Signed owner approval missing",
                    "failure_reason": "signed_approval_missing",
                    "returncode": 126,
                }
            result = self._run(["worker-admin", ticket], 120, privileged=True)
            if isinstance(result, dict) and isinstance(result.get("stderr"), str):
                marker = re.search(
                    r"\n?\[CONEALE_FAILURE_REASON:([a-z0-9_]+)\]\s*$",
                    result["stderr"],
                )
                if marker:
                    result["failure_reason"] = marker.group(1)
                    result["stderr"] = result["stderr"][: marker.start()].rstrip()
                elif (
                    op == "remote_ssh_admin"
                    and result.get("returncode") not in (0, None)
                    and not result.get("failure_reason")
                ):
                    from control_plane.remote_ssh import classify_ssh_failure

                    result["failure_reason"] = classify_ssh_failure(
                        int(result["returncode"]), result.get("stderr", "")
                    )
            return result
        if op == "service_status":
            from node_agent.system_management.services import ServiceManager

            name = payload.get("service", "")
            return {
                "service": name,
                "status": ServiceManager().get_status(name),
                "returncode": 0,
            }
        if op == "service_restart":
            from node_agent.system_management.services import ServiceManager

            name = payload.get("service", "")
            ok = ServiceManager().restart_service(name)
            return {"service": name, "restarted": ok, "returncode": 0 if ok else 1}
        return {"error": f"Unsupported operation: {op}", "returncode": 2}
