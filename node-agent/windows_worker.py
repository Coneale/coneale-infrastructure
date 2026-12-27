"""Windows worker: reuse the existing outbound heartbeat and result protocol."""
from __future__ import annotations

import argparse
import ctypes
import os
import platform
import subprocess
import threading
from pathlib import Path
from ctypes import wintypes

from node_agent.core.agent import NodeAgent

CAPABILITIES = ["terminal", "windows", "interactive-session", "desktop-qa"]
MAX_OUTPUT = 32768


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in
        ("total", "available", "page_total", "page_available", "virtual_total",
         "virtual_available", "extended_available")
    ]


def telemetry():
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.GetTickCount64.restype = ctypes.c_ulonglong
    return status.total // 1024, status.available // 1024, kernel.GetTickCount64() // 1000


def elevated():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def command_for(task):
    if task.get("approved") is not True:
        raise PermissionError("Windows execution requires explicit owner approval")
    payload = task.get("payload") or {}
    op = task.get("operation")
    if op == "exec":
        argv = payload.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            raise ValueError("Expected argv array")
        if len(argv) > 128 or sum(map(len, argv)) > 16384 or any("\x00" in x for x in argv):
            raise ValueError("Invalid command arguments")
        if Path(argv[0]).suffix.lower() in {".bat", ".cmd"}:
            raise ValueError("Use an explicitly approved PowerShell script for batch commands")
        return argv
    if op == "shell":
        script = payload.get("command")
        if not isinstance(script, str) or not script.strip() or len(script) > 16384 or "\x00" in script:
            raise ValueError("Invalid PowerShell script")
        return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
    raise ValueError("Unsupported Windows operation")


class WindowsRunner:
    def execute(self, task):
        try:
            if elevated():
                raise PermissionError("Refusing to execute as administrator")
            argv = command_for(task)
            timeout = min(3600, max(1, int(task.get("timeout_seconds") or (task.get("payload") or {}).get("timeout", 300))))
            # No node bearer token is passed through the environment.
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PAI_")}
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, shell=False, env=env,
                                 creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        except (OSError, ValueError, PermissionError, TypeError) as e:
            return {"returncode": 126, "error": str(e)}
        buffers = [bytearray(), bytearray()]
        truncated = [False, False]
        def drain(i, stream):
            try:
                while chunk := stream.read(8192):
                    room = MAX_OUTPUT - len(buffers[i])
                    buffers[i].extend(chunk[:room])
                    truncated[i] |= len(chunk) > room
            except OSError:
                pass
        threads = [threading.Thread(target=drain, args=(i, s), daemon=True)
                   for i, s in enumerate((p.stdout, p.stderr))]
        for thread in threads:
            thread.start()
        expired = False
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            expired = True
            try:
                subprocess.run(["taskkill.exe", "/PID", str(p.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        for thread in threads:
            thread.join(2)
        def output(i):
            return bytes(buffers[i]).decode("utf-8", errors="replace") + (
                "\n...[output truncated]" if truncated[i] or threads[i].is_alive() else "")
        result = {"returncode": 124 if expired else p.returncode,
                  "stdout": output(0), "stderr": output(1)}
        if expired:
            result["error"] = "Execution timed out; process tree termination attempted"
        return result


class WindowsNode(NodeAgent):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runner = WindowsRunner()

    def get_node_status(self):
        total, available, uptime = telemetry()
        return {"node_id": self.node_id, "hostname": platform.node(),
                "architecture": platform.machine(), "platform": platform.platform(),
                "cpu_count": os.cpu_count() or 1, "memory_total_kb": total,
                "memory_available_kb": available, "uptime_seconds": uptime,
                "tailscale_ip": os.environ.get("PAI_TAILSCALE_IP"), "status": "healthy",
                "capabilities": CAPABILITIES}

    def register(self, *args, **kwargs):
        raise RuntimeError("Use owner-local provisioning, not remote enrollment")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--token-file", required=True, type=Path)
    parser.add_argument("--heartbeat-only", action="store_true")
    parser.add_argument("--tailscale-ip")
    args = parser.parse_args()
    if os.name != "nt" or elevated():
        parser.error("Run as a normal Windows user")
    token = args.token_file.read_text(encoding="utf-8").strip()
    if not token.startswith("pai_node_"):
        parser.error("Invalid node credential")
    os.environ["PAI_NODE_PENDING_DIR"] = str(args.token_file.parent / "pending-results")
    if args.tailscale_ip:
        os.environ["PAI_TAILSCALE_IP"] = args.tailscale_ip
    agent = WindowsNode(args.node_id, "http://100.86.220.83:18080/pi/api", token)
    if args.heartbeat_only:
        agent.http.post(f"{agent.api_url}/v1/nodes/{agent.node_id}/heartbeat",
                        headers=agent._headers(), json=agent.get_node_status()).raise_for_status()
        print("Heartbeat authenticated")
    else:
        agent.run_forever()


if __name__ == "__main__":
    main()
