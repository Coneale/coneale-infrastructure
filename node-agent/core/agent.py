"""Long-running outbound-poll node agent."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from node_agent.execution.runner import TaskRunner


class NodeAgent:
    def __init__(
        self,
        node_id: str,
        api_url: str,
        node_token: str = "",
        poll_interval: float = 3.0,
        progress_interval: float = 2.0,
        http_client: httpx.Client | None = None,
    ):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise RuntimeError("Node Agent must never run as root")
        self.node_id = node_id
        self.api_url = api_url.rstrip("/")
        self.node_token = node_token
        self.poll_interval = poll_interval
        self.progress_interval = max(0.2, float(progress_interval))
        trust_env = os.environ.get("PAI_HTTP_TRUST_ENV", "false").lower() == "true"
        self.http = http_client or httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0), trust_env=trust_env
        )
        self.runner = TaskRunner()
        pending = os.environ.get("PAI_NODE_PENDING_DIR")
        self.pending_dir = Path(pending).expanduser() if pending else None
        if self.pending_dir:
            self.pending_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.pending_dir, 0o700)
        self._running = False
        self._active_task_id: str | None = None
        self._lock = threading.Lock()
        self._helper_probe_cache: tuple[float, dict[str, Any]] | None = None
        self._last_cpu_sample: tuple[int, int] | None = None

    def _headers(self) -> dict[str, str]:
        if not self.node_token:
            raise RuntimeError("Node token is not configured")
        return {"Authorization": f"Bearer {self.node_token}"}

    @staticmethod
    def _uptime() -> int:
        try:
            return int(float(Path("/proc/uptime").read_text().split()[0]))
        except Exception:
            return 0

    def _probe_helper_capabilities(self) -> dict[str, Any]:
        """Inspect user-context graphical session and CLIs via the narrow execution helper."""
        helper = self.runner.execution_helper
        if not helper or not Path(helper).is_file():
            return {}
        now = time.monotonic()
        if self._helper_probe_cache and now - self._helper_probe_cache[0] < 60.0:
            return self._helper_probe_cache[1]
        probe_script = (
            "import glob, json, os, platform, shutil, subprocess\n"
            "from pathlib import Path\n"
            "home = Path.home()\n"
            "node_bins = []\n"
            "for entry in (home / '.local/opt').glob('node-v*/bin'):\n"
            "    if entry.is_dir():\n"
            "        ver = tuple(int(p) for p in entry.parent.name.removeprefix('node-v').split('-',1)[0].split('.') if p.isdigit())\n"
            "        node_bins.append((ver, str(entry)))\n"
            "node_bins.sort(reverse=True)\n"
            "turso_bins = [str(p) for p in sorted((home / '.local/opt').glob('turso-*'), reverse=True) if p.is_dir()]\n"
            "path = ':'.join([*[d for _, d in node_bins], str(home/'.local/bin'), str(home/'.npm-global/bin'), *turso_bins, '/usr/local/bin', os.environ.get('PATH','')])\n"
            "wayland = []\n"
            "for d in (os.environ.get('XDG_RUNTIME_DIR',''), f'/run/user/{os.getuid()}', '/run/user/1000'):\n"
            "    if d and os.path.isdir(d):\n"
            "        wayland.extend(glob.glob(os.path.join(d, 'wayland-*')))\n"
            "        if wayland: break\n"
            "tools = {t: bool(shutil.which(t, path=path)) for t in ('gh','wrangler','render','gcloud','oci','vercel','turso','neonctl','cloudflared','grim','wtype','node','python3')}\n"
            "browser = next((b for b in ('google-chrome','google-chrome-stable','chromium','chromium-browser','microsoft-edge') if shutil.which(b, path=path)), None)\n"
            "specs = {\n"
            "  'wrangler': ('cloudflare', ['--version'], ['whoami']),\n"
            "  'render': ('render', ['--version'], ['whoami']),\n"
            "  'gh': ('github', ['--version'], ['auth', 'status']),\n"
            "  'gcloud': ('gcp', ['--version'], ['auth', 'list', '--format=json']),\n"
            "  'oci': ('oci', ['--version'], None),\n"
            "  'vercel': ('vercel', ['--version'], ['whoami']),\n"
            "  'turso': ('turso', ['--version'], ['auth', 'token']),\n"
            "  'neonctl': ('neon', ['--version'], ['me']),\n"
            "}\n"
            "cli_caps = []\n"
            "env = {**os.environ, 'PATH': path, 'DO_NOT_TRACK': '1', 'NO_COLOR': '1'}\n"
            "if (home / '.config/.wrangler').is_dir(): env.setdefault('XDG_CONFIG_HOME', str(home / '.config'))\n"
            "def is_runtime_err(txt):\n"
            "  low = (txt or '').lower()\n"
            "  return any(k in low for k in ('requires at least node', 'requires node.js', 'requires node ', 'unsupported node', 'incompatible node'))\n"
            "for name, (prov, vargs, aargs) in specs.items():\n"
            "  b = shutil.which(name, path=path)\n"
            "  if not b:\n"
            "    cli_caps.append({'cli':name,'provider':prov,'status':'missing','installation_scope':'missing','on_path':False,'path':None,'version':None,'architecture':platform.machine(),'detail':f'{name} is not installed'})\n"
            "    continue\n"
            "  scope = 'system' if b.startswith(('/usr/bin/','/usr/local/bin/','/bin/')) else 'execution_helper'\n"
            "  ver = None\n"
            "  ver_err = None\n"
            "  try:\n"
            "    vp = subprocess.run([b,*vargs],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=6,env=env)\n"
            "    vout = (vp.stdout or '').strip()\n"
            "    if vp.returncode != 0 and is_runtime_err(vout):\n"
            "      ver_err = vout.splitlines()[0][:160]\n"
            "    elif vout:\n"
            "      ver = vout.splitlines()[0][:120]\n"
            "  except Exception:\n"
            "    pass\n"
            "  if ver_err:\n"
            "    cli_caps.append({'cli':name,'provider':prov,'status':'runtime_incompatible','installation_scope':scope,'on_path':True,'path':b,'version':None,'architecture':platform.machine(),'detail':ver_err})\n"
            "    continue\n"
            "  status, detail = 'unauthenticated', f'{name} requires authentication'\n"
            "  if name == 'oci':\n"
            "    if (home/'.oci/config').is_file(): status, detail = 'operational', 'OCI CLI config present'\n"
            "    else: status, detail = 'unauthenticated', 'OCI CLI installed; ~/.oci/config not present'\n"
            "  elif aargs:\n"
            "    try:\n"
            "      ap = subprocess.run([b,*aargs],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=8,env=env)\n"
            "      out = (ap.stdout or '').strip(); low = out.lower()\n"
            "      if ap.returncode != 0 and is_runtime_err(out):\n"
            "        status, detail = 'runtime_incompatible', out.splitlines()[0][:160]\n"
            "      elif ap.returncode == 0 and 'not authenticated' not in low and 'login' not in low:\n"
            "        if name == 'gcloud':\n"
            "          if out == '[]' or not out: status, detail = 'unauthenticated', 'No active gcloud account'\n"
            "          else:\n"
            "            pp = subprocess.run([b,'config','get-value','project'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=6,env=env)\n"
            "            pout = (pp.stdout or '').strip()\n"
            "            if pp.returncode != 0 or not pout or pout == '(unset)': status, detail = 'workspace_required', 'gcloud authenticated; active project unset'\n"
            "            else: status, detail = 'operational', f'gcloud operational (project: {pout})'\n"
            "        elif name == 'render':\n"
            "          wp = subprocess.run([b,'workspace','current','--output','json'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=6,env=env)\n"
            "          wout = (wp.stdout or '').strip(); wlow = wout.lower()\n"
            "          if wp.returncode != 0 or not wout or 'no active workspace' in wlow or 'workspace not set' in wlow or wout in ('null','{}'):\n"
            "            status, detail = 'workspace_required', 'Render workspace selection required (`render workspace set <id>`)'\n"
            "          else:\n"
            "            sp = subprocess.run([b,'services','--confirm','-o','json'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=8,env=env)\n"
            "            if sp.returncode != 0: status, detail = 'service_inventory_unavailable', 'Render workspace selected but `render services` probe failed'\n"
            "            else: status, detail = 'operational', 'render operational (workspace + services verified)'\n"
            "        elif name in ('gh','turso','neonctl','vercel'):\n"
            "          check_cmd = {'gh':['api','user','--jq','.login'],'turso':['db','list'],'neonctl':['projects','list'],'vercel':['projects','ls']}[name]\n"
            "          fp = subprocess.run([b,*check_cmd],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=8,env=env)\n"
            "          if fp.returncode == 0: status, detail = 'operational', f'{name} authenticated and operational via execution_helper'\n"
            "          else: status, detail = 'service_inventory_unavailable', f'{name} authenticated but functional API check failed'\n"
            "        else: status, detail = 'operational', f'{name} authenticated via execution_helper'\n"
            "      elif any(tok in low for tok in ('permission','forbidden','insufficient','403','scope')):\n"
            "        status, detail = 'insufficient_permissions', f'{name} insufficient permissions'\n"
            "    except Exception:\n"
            "      status, detail = 'unavailable', f'{name} auth probe timed out'\n"
            "  cli_caps.append({'cli':name,'provider':prov,'status':status,'installation_scope':scope,'on_path':True,'path':b,'version':ver,'architecture':platform.machine(),'detail':detail})\n"
            "ssd = any(Path(d).exists() for d in ('/dev/nvme0n1','/dev/sda'))\n"
            "study = os.access(home/'.local/share/coneale-study/venv/bin/python', os.X_OK) and (home/'.hermes-pi/skills/study-notes/scripts/study.py').is_file()\n"
            "print(json.dumps({'wayland':bool(wayland),'tools':tools,'browser':browser,'study':study,'cli_capabilities':cli_caps,'ssd_present':ssd,'cf_token_file':(home/'.config/coneale/cloudflare-api.token').is_file()}))\n"
        )
        try:
            proc = subprocess.run(
                ["/usr/bin/sudo", "-n", helper, "user-exec", "--", "python3", "-c", probe_script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parsed = json.loads(proc.stdout.strip())
                self._helper_probe_cache = (now, parsed)
                return parsed
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        return {}

    def _detect_environment_capabilities(self) -> dict[str, Any]:
        """Inspect local desktop, browser, storage mounts, and installed CLIs without failing."""
        capabilities = ["terminal", "systemd", "context"]
        desktop_session = None
        desktop_available = False
        desktop_via = None
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        for candidate_uid in (uid, 1000):
            runtime_dir = Path(f"/run/user/{candidate_uid}")
            try:
                if runtime_dir.is_dir() and list(runtime_dir.glob("wayland-*")):
                    desktop_available = True
                    desktop_session = "wayland"
                    desktop_via = "direct"
                    capabilities.extend(["graphical", "wayland"])
                    break
            except OSError:
                pass
        if not desktop_available and os.environ.get("DISPLAY"):
            desktop_available = True
            desktop_session = "x11"
            desktop_via = "direct"
            capabilities.extend(["graphical", "x11"])
        browser_path = None
        for b in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(b)
            if found:
                browser_path = found
                break
        if browser_path:
            capabilities.append("browser")
        tools: dict[str, bool] = {}
        for tool in ("gh", "wrangler", "render", "gcloud", "oci", "vercel", "turso", "neonctl", "cloudflared", "grim", "wtype", "node", "python3"):
            tools[tool] = bool(shutil.which(tool) or (Path.home() / ".local/bin" / tool).is_file())
        helper_data = self._probe_helper_capabilities()
        if helper_data:
            if not desktop_available and helper_data.get("wayland"):
                desktop_available = True
                desktop_session = "wayland"
                desktop_via = "execution_helper"
                capabilities.extend(["graphical", "wayland"])
            if not browser_path and helper_data.get("browser"):
                browser_path = helper_data["browser"]
                capabilities.append("browser")
            for k, v in (helper_data.get("tools") or {}).items():
                if v:
                    tools[k] = True
        home = Path.home()
        if helper_data.get("study") or (
            os.access(home / ".local/share/coneale-study/venv/bin/python", os.X_OK)
            and (home / ".hermes-pi/skills/study-notes/scripts/study.py").is_file()
        ):
            capabilities.append("study")
        mounts: list[dict[str, Any]] = []
        low_disk_warning = False
        for mount_point in ("/", "/mnt/pi_data"):
            mp = Path(mount_point)
            if mp.exists() and (mount_point == "/" or os.path.ismount(mount_point)):
                try:
                    u = shutil.disk_usage(mount_point)
                    total_mb = u.total // (1024 * 1024)
                    avail_mb = u.free // (1024 * 1024)
                    used_pct = round(((u.total - u.free) / u.total) * 100.0, 1) if u.total else 0.0
                    if mount_point == "/" and (avail_mb < 5120 or used_pct >= 85.0):
                        low_disk_warning = True
                    mounts.append({
                        "mount": mount_point,
                        "total_mb": total_mb,
                        "available_mb": avail_mb,
                        "used_percent": used_pct,
                    })
                except OSError:
                    pass
        return {
            "capabilities": sorted(set(capabilities)),
            "desktop_available": desktop_available,
            "desktop_session": desktop_session,
            "desktop_via": desktop_via,
            "browser_available": bool(browser_path),
            "browser_binary": Path(browser_path).name if browser_path else None,
            "installed_tools": tools,
            "cli_capabilities": helper_data.get("cli_capabilities") or [],
            "cloudflare_token_configured": bool(helper_data.get("cf_token_file")),
            "ssd_present": helper_data.get("ssd_present"),
            "mounts": mounts,
            "low_disk_warning": low_disk_warning,
        }

    def get_node_status(self) -> dict[str, Any]:
        mem_total = mem_available = 0
        cpu_percent = None
        try:
            fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
            values = [int(value) for value in fields[:8]]
            idle = values[3] + values[4]
            total = sum(values)
            previous = self._last_cpu_sample
            self._last_cpu_sample = (total, idle)
            if previous:
                total_delta = total - previous[0]
                idle_delta = idle - previous[1]
                if total_delta > 0:
                    cpu_percent = round(max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100)), 1)
        except (OSError, ValueError, IndexError):
            pass
        try:
            load1, load5, _ = os.getloadavg()
        except (AttributeError, OSError):
            load1 = load5 = None
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_available = int(line.split()[1])
        except Exception:
            pass
        admin_ready=False
        try:
            cfg=Path("/etc/personal-ai/worker-admin-node")
            admin_ready=(cfg.is_file() and cfg.stat().st_uid==0 and cfg.read_text().strip()==self.node_id
                and Path("/etc/personal-ai/worker-admin-public.pem").is_file()
                and Path("/usr/local/libexec/pai-worker-admin").is_file()
                and bool(self.runner.execution_helper))
        except OSError:
            pass
        storage_total_mb = storage_available_mb = 0
        try:
            usage = shutil.disk_usage("/")
            storage_total_mb = usage.total // (1024 * 1024)
            storage_available_mb = usage.free // (1024 * 1024)
        except OSError:
            pass
        env_caps = self._detect_environment_capabilities()
        from node_agent.core.resource_limits import limits
        resource_limits=limits()
        if resource_limits['memory_limit_bytes'] is not None:
            mem_total=min(mem_total,resource_limits['memory_limit_bytes']//1024)
            mem_available=min(mem_available,max(0,(resource_limits['memory_limit_bytes']-(resource_limits['memory_current_bytes'] or 0))//1024))
        return {
            **resource_limits,
            "worker_admin_ready":admin_ready,
            "node_id": self.node_id,
            "hostname": platform.node(),
            "architecture": platform.machine(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count() or 1,
            "cpu_percent": cpu_percent,
            "load1": round(load1, 2) if load1 is not None else None,
            "load5": round(load5, 2) if load5 is not None else None,
            "memory_total_kb": mem_total,
            "memory_available_kb": mem_available,
            "storage_total_mb": storage_total_mb,
            "storage_available_mb": storage_available_mb,
            "uptime_seconds": self._uptime(),
            "tailscale_ip": os.environ.get("PAI_TAILSCALE_IP") or None,
            "active_task_id": self._active_task_id,
            "worker_version": "0.2.0",
            "desktop_available": env_caps["desktop_available"],
            "desktop_session": env_caps["desktop_session"],
            "desktop_via": env_caps["desktop_via"],
            "browser_available": env_caps["browser_available"],
            "browser_binary": env_caps["browser_binary"],
            "installed_tools": env_caps["installed_tools"],
            "cli_capabilities": env_caps["cli_capabilities"],
            "cloudflare_token_configured": env_caps["cloudflare_token_configured"],
            "ssd_present": env_caps["ssd_present"],
            "low_disk_warning": env_caps["low_disk_warning"],
            "mounts": env_caps["mounts"],
            "status": "healthy",
        }

    def register(self, enrollment_token: str, tailscale_ip: str | None = None) -> str:
        status = self.get_node_status()
        env_caps = self._detect_environment_capabilities()
        tailscale_ip = tailscale_ip or os.environ.get("PAI_TAILSCALE_IP") or None
        response = self.http.post(
            f"{self.api_url}/v1/nodes/register",
            headers={"X-Node-Enrollment-Token": enrollment_token},
            json={
                "node_id": self.node_id,
                "hostname": status["hostname"],
                "architecture": status["architecture"],
                "ram_mb": status["memory_total_kb"] // 1024,
                "tier": os.environ.get("PAI_NODE_TIER", "primary_worker"),
                "capabilities": env_caps["capabilities"],
                "tailscale_ip": tailscale_ip,
                "metadata": status,
            },
        )
        response.raise_for_status()
        self.node_token = response.json()["node_token"]
        return self.node_token

    def _persist_pending_result(
        self, task_id: str, payload: dict[str, Any]
    ) -> Path | None:
        if not self.pending_dir:
            return None
        if not task_id.startswith("task_") or not task_id.replace("_", "").isalnum():
            raise ValueError("Invalid task ID for pending result")
        target = self.pending_dir / f"{task_id}.json"
        temporary = self.pending_dir / f".{task_id}.{os.getpid()}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(
                {"task_id": task_id, "payload": payload}, stream, separators=(",", ":")
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        return target

    def _report_pending_result(
        self, task_id: str, payload: dict[str, Any], path: Path | None
    ) -> bool:
        response = self.http.post(
            f"{self.api_url}/v1/nodes/{self.node_id}/tasks/{task_id}/result",
            headers=self._headers(),
            json=payload,
        )
        if response.status_code == 409:
            if path:
                path.unlink(missing_ok=True)
            return False
        response.raise_for_status()
        if path:
            path.unlink(missing_ok=True)
        return True

    def flush_pending_results(self) -> None:
        if not self.pending_dir or not self.pending_dir.exists():
            return
        for path in sorted(self.pending_dir.glob("task_*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                self._report_pending_result(record["task_id"], record["payload"], path)
            except (
                OSError,
                ValueError,
                KeyError,
                json.JSONDecodeError,
                httpx.HTTPError,
            ):
                # Keep the durable result and retry after the next API reconnect.
                continue

    def _send_heartbeat(self) -> None:
        status = self.get_node_status()
        self.http.post(
            f"{self.api_url}/v1/nodes/{self.node_id}/heartbeat",
            headers=self._headers(),
            json=status,
        ).raise_for_status()

    def _send_task_progress(
        self,
        task_id: str,
        logs: list[dict[str, str]],
        progress_message: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"logs": logs}
        if progress_message is not None:
            body["progress_message"] = progress_message
        try:
            response = self.http.post(
                f"{self.api_url}/v1/nodes/{self.node_id}/tasks/{task_id}/progress",
                headers=self._headers(),
                json=body,
            )
            if response.status_code == 404:
                return {"cancel_requested": False}
            if response.status_code == 409:
                return {"cancel_requested": False}
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError:
            return {"cancel_requested": False}

    def _execute_task_with_streaming(self, task: dict[str, Any]) -> dict[str, Any]:
        task_id = task["task_id"]
        log_lock = threading.Lock()
        pending_logs: list[dict[str, str]] = []
        cancel_event = threading.Event()
        holder: dict[str, Any] = {}

        def on_output(stream: str, chunk: str) -> None:
            if not chunk:
                return
            with log_lock:
                # Split large chunks to fit TaskLogChunk max_length=16384
                for idx in range(0, len(chunk), 16000):
                    pending_logs.append({"stream": stream, "chunk": chunk[idx : idx + 16000]})

        def worker() -> None:
            try:
                holder["result"] = self.runner.execute(
                    task, on_output=on_output, cancel_event=cancel_event
                )
            except Exception as exc:
                holder["result"] = {"error": f"{type(exc).__name__}: {exc}", "returncode": 1}

        with self._lock:
            self._active_task_id = task_id
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        last_heartbeat = time.monotonic()
        heartbeat_interval = max(10.0, self.poll_interval * 3)
        streamed = False
        try:
            while thread.is_alive():
                thread.join(timeout=self.progress_interval)
                now = time.monotonic()
                if not thread.is_alive() and not streamed:
                    break
                streamed = True
                with log_lock:
                    batch = pending_logs[:64]
                    del pending_logs[:64]
                if thread.is_alive() or batch:
                    progress = self._send_task_progress(
                        task_id,
                        batch,
                        progress_message="Running" if thread.is_alive() else "Completing",
                    )
                    if progress.get("cancel_requested"):
                        cancel_event.set()
                if thread.is_alive() and (now - last_heartbeat) >= heartbeat_interval:
                    try:
                        self._send_heartbeat()
                    except httpx.HTTPError:
                        pass
                    last_heartbeat = now
            # Drain any remaining logs emitted during a streamed long-running task
            while streamed:
                with log_lock:
                    batch = pending_logs[:64]
                    del pending_logs[:64]
                if not batch:
                    break
                self._send_task_progress(task_id, batch, progress_message="Completing")
        finally:
            with self._lock:
                self._active_task_id = None
        return holder.get("result", {"error": "Task execution produced no result", "returncode": 1})

    def run_once(self) -> bool:
        self.flush_pending_results()
        self._send_heartbeat()
        response = self.http.post(
            f"{self.api_url}/v1/nodes/{self.node_id}/tasks/next",
            headers=self._headers(),
        )
        response.raise_for_status()
        task = response.json().get("task")
        if not task:
            return False
        result = self._execute_task_with_streaming(task)
        payload: dict[str, Any] = {"result": result}
        if result.get("error"):
            payload["error"] = str(result["error"])[:2048]
        pending_path = self._persist_pending_result(task["task_id"], payload)
        self._report_pending_result(task["task_id"], payload, pending_path)
        return True

    def run_forever(self) -> None:
        self._running = True
        while self._running:
            try:
                self.run_once()
            except (httpx.HTTPError, OSError):
                pass
            time.sleep(self.poll_interval)

    def stop(self) -> None:
        self._running = False
        self.http.close()
