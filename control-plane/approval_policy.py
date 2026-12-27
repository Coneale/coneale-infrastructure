"""Approval friction policy, distinct from authorization and execution policy.

Unknown or programmable operations are critical. A routine decision still
requires an independently authenticated owner; no scope or task is granted here.
"""
import re
import shlex

from control_plane.authorization.scopes import _literal_inspection_chain


def approval_level(task: dict) -> str:
    op = task.get("operation")
    payload = task.get("payload")
    if not isinstance(payload, dict):
        return "critical"
    if op == "service_status" and set(payload) <= {"service", "timeout"}:
        name = payload.get("service")
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", name):
            return "routine"
    if op == "shell" and set(payload) <= {"command", "timeout"}:
        command = payload.get("command")
        if isinstance(command, str) and _literal_inspection_chain(command):
            return "routine"
    if op == "exec" and set(payload) <= {"argv", "timeout"}:
        argv = payload.get("argv")
        if isinstance(argv, str):
            try:
                argv = shlex.split(argv)
            except ValueError:
                return "critical"
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            return "critical"
        if argv in (["hostname"], ["uptime"], ["uname", "-m"], ["free", "-m"], ["df", "-h"], ["lsblk", "-o", "NAME,SIZE,TYPE,MOUNTPOINTS"]):
            return "routine"
        if _literal_inspection_chain(shlex.join(argv)):
            return "routine"
        # Fixed Git inspection forms, no arbitrary config, pager or diff helper.
        if argv in (["git", "status"], ["git", "status", "--short"], ["git", "branch", "--show-current"], ["git", "rev-parse", "HEAD"], ["git", "diff", "--check"], ["git", "log", "-1", "--oneline"]):
            return "routine"
    if op == "remote_ssh_admin":
        from control_plane.remote_ssh import is_read_only_remote_ssh
        if is_read_only_remote_ssh(payload):
            return "routine"
    return "critical"
