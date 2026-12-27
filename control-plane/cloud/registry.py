"""Extensible cloud provider adapters and native CLI capability checks."""

from __future__ import annotations

import json
import os
import platform
import shutil
import signal
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

AUTH_STATES = (
    "not_connected",
    "authorization_required",
    "configuration_required",
    "connected",
    "expired",
    "insufficient_permissions",
    "unavailable",
    "revoked",
)

CLI_STATES = (
    "missing",
    "off_path",
    "runtime_incompatible",
    "unauthenticated",
    "workspace_required",
    "service_inventory_unavailable",
    "insufficient_permissions",
    "operational",
)

SENSITIVE_CLOUD_OPERATIONS = {
    "deploy",
    "deploy_pages",
    "rollback",
    "dns_update",
    "domain_bind",
    "backup_create",
    "backup_restore",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _central_cloud_dir() -> Path:
    return Path(os.environ.get("CONEALE_CLOUD_CREDENTIALS_DIR", "/etc/personal-ai/cloud"))


def _read_secret_file(path: Path) -> str:
    try:
        if path.is_file() and not path.is_symlink():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    return ""


def _resolve_central_secret(
    env_vars: tuple[str, ...],
    central_filenames: tuple[str, ...],
    config: dict[str, Any] | None = None,
    user_paths: tuple[Path, ...] = (),
) -> str:
    """Resolve a provider secret cleanly, prioritizing env and Oracle central storage."""
    for name in env_vars:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    custom_path = (config or {}).get("credential_path")
    if isinstance(custom_path, str) and custom_path.strip():
        token = _read_secret_file(Path(custom_path).expanduser())
        if token:
            return token
    central_dir = _central_cloud_dir()
    for fname in central_filenames:
        token = _read_secret_file(central_dir / fname)
        if token:
            return token
    for candidate in user_paths:
        token = _read_secret_file(candidate)
        if token:
            return token
    return ""


@dataclass(frozen=True)
class CLISpec:
    name: str
    provider: str
    version_args: tuple[str, ...]
    auth_args: tuple[str, ...] | None = None
    fallback_dirs: tuple[str, ...] = ("~/.local/bin", "/usr/local/bin", "/usr/bin")
    npx_cache_match: bool = False


CLI_SPECS: dict[str, CLISpec] = {
    "lightning":CLISpec(name="lightning",provider="lightning",version_args=("--version",),auth_args=("auth","status","-o","json")),
    "wrangler": CLISpec(
        name="wrangler",
        provider="cloudflare",
        version_args=("--version",),
        auth_args=("whoami",),
        fallback_dirs=("~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
        npx_cache_match=True,
    ),
    "render": CLISpec(
        name="render",
        provider="render",
        version_args=("--version",),
        auth_args=("whoami",),
    ),
    "gh": CLISpec(
        name="gh",
        provider="github",
        version_args=("--version",),
        auth_args=("auth", "status"),
    ),
    "gcloud": CLISpec(
        name="gcloud",
        provider="gcp",
        version_args=("--version",),
        auth_args=("auth", "list", "--format=json"),
        fallback_dirs=("~/.local/bin", "~/google-cloud-sdk/bin", "/usr/local/bin", "/usr/bin"),
    ),
    "oci": CLISpec(
        name="oci",
        provider="oci",
        version_args=("--version",),
        auth_args=None,
    ),
    "vercel": CLISpec(
        name="vercel",
        provider="vercel",
        version_args=("--version",),
        auth_args=("whoami",),
        fallback_dirs=("~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
    ),
    "turso": CLISpec(
        name="turso",
        provider="turso",
        version_args=("--version",),
        auth_args=("auth", "token"),
        fallback_dirs=("~/.local/bin", "~/.turso/bin", "/usr/local/bin"),
    ),
    "neonctl": CLISpec(
        name="neonctl",
        provider="neon",
        version_args=("--version",),
        auth_args=("me",),
        fallback_dirs=("~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
    ),
}


def _discover_extra_bin_dirs() -> list[str]:
    """Return user-local tool & modern Node.js runtime directories in precedence order."""
    home = Path.home()
    dirs: list[str] = []
    node_opt: list[tuple[tuple[int, ...], str]] = []
    opt_root = home / ".local" / "opt"
    if opt_root.is_dir():
        for entry in opt_root.glob("node-v*/bin"):
            if entry.is_dir():
                ver_raw = entry.parent.name.removeprefix("node-v").split("-", 1)[0]
                parts = tuple(int(p) for p in ver_raw.split(".") if p.isdigit())
                node_opt.append((parts, str(entry)))
        for entry in sorted(opt_root.glob("turso-*"), reverse=True):
            if entry.is_dir():
                dirs.append(str(entry))
    node_opt.sort(reverse=True)
    result = [d for _, d in node_opt]
    for base in (home / ".local" / "bin", home / ".npm-global" / "bin", home / ".turso" / "bin"):
        if base.is_dir():
            result.append(str(base))
    result.extend(dirs)
    return result


def _is_runtime_incompatible(output: str) -> bool:
    low = (output or "").lower()
    return any(
        tok in low
        for tok in (
            "requires at least node",
            "requires node.js",
            "requires node ",
            "unsupported node",
            "incompatible node",
        )
    )


def _find_cli_binary(spec: CLISpec) -> tuple[str | None, bool]:
    """Return (executable_path, on_path)."""
    on_path = shutil.which(spec.name)
    if on_path:
        return on_path, True
    for raw_dir in spec.fallback_dirs:
        candidate = Path(raw_dir).expanduser() / spec.name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate), False
    if spec.name == "turso":
        opt_root = Path("~/.local/opt").expanduser()
        if opt_root.is_dir():
            for match in sorted(opt_root.glob("turso-*/turso"), reverse=True):
                if match.is_file() and os.access(match, os.X_OK):
                    return str(match), False
    if spec.npx_cache_match:
        npx_root = Path("~/.npm/_npx").expanduser()
        if npx_root.is_dir():
            for match in sorted(npx_root.glob(f"*/node_modules/.bin/{spec.name}")):
                if match.is_file() and os.access(match, os.X_OK):
                    return str(match), False
    return None, False


def _run_cli_probe(argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str]:
    merged_env = dict(os.environ)
    extra_bins = _discover_extra_bin_dirs()
    if extra_bins:
        existing_path = merged_env.get("PATH", "")
        merged_env["PATH"] = ":".join([*extra_bins, existing_path]) if existing_path else ":".join(extra_bins)
    if env:
        merged_env.update(env)
    merged_env.setdefault("DO_NOT_TRACK", "1")
    merged_env.setdefault("NO_COLOR", "1")
    proc = None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
            env=merged_env,
        )
        out, _ = proc.communicate(timeout=8)
        return proc.returncode or 0, (out or "").strip()
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
        return 127, "CLI probe timed out"
    except OSError as exc:
        return 127, str(exc)


def _installation_scope(binary: str | None) -> str:
    if not binary:
        return "missing"
    p = str(binary)
    if p.startswith(("/usr/bin/", "/usr/local/bin/", "/bin/", "/usr/sbin/", "/sbin/")):
        return "system"
    return "user_local"


def check_cli_capability(name: str, *, run_auth_check: bool = True, scope_override: str | None = None) -> dict[str, Any]:
    """Inspect a cloud CLI without mutating host state or leaking credentials."""
    spec = CLI_SPECS.get(name)
    if not spec:
        raise ValueError(f"Unsupported CLI: {name}")
    arch = platform.machine()
    binary, on_path = _find_cli_binary(spec)
    if not binary:
        return {
            "cli": name,
            "provider": spec.provider,
            "status": "missing",
            "installation_scope": "missing",
            "on_path": False,
            "path": None,
            "version": None,
            "architecture": arch,
            "detail": f"{name} is not installed on this node",
        }
    install_scope = scope_override or _installation_scope(binary)
    rc, ver_out = _run_cli_probe([binary, *spec.version_args])
    version_line = ver_out.splitlines()[0][:120] if ver_out else None
    if rc != 0 and _is_runtime_incompatible(ver_out):
        return {
            "cli": name,
            "provider": spec.provider,
            "status": "runtime_incompatible",
            "installation_scope": install_scope,
            "on_path": on_path,
            "path": binary,
            "version": None,
            "architecture": arch,
            "detail": ver_out.splitlines()[0][:160] if ver_out else f"{name} runtime is incompatible",
        }
    if not on_path:
        return {
            "cli": name,
            "provider": spec.provider,
            "status": "off_path",
            "installation_scope": install_scope,
            "on_path": False,
            "path": binary,
            "version": version_line,
            "architecture": arch,
            "detail": f"{name} found at {binary} ({install_scope}) but is not on default PATH",
        }
    if not run_auth_check:
        return {
            "cli": name,
            "provider": spec.provider,
            "status": "unauthenticated",
            "installation_scope": install_scope,
            "on_path": True,
            "path": binary,
            "version": version_line,
            "architecture": arch,
            "detail": "Auth check skipped",
        }
    auth_status, detail = _probe_cli_auth(spec, binary)
    return {
        "cli": name,
        "provider": spec.provider,
        "status": auth_status,
        "installation_scope": install_scope,
        "on_path": True,
        "path": binary,
        "version": version_line,
        "architecture": arch,
        "detail": detail,
    }


def _probe_render_cli(binary: str, *, allow_recovery: bool = False) -> tuple[str, str]:
    """Verify Render auth, active workspace selection, and live service inventory."""
    rc, out = _run_cli_probe([binary, "whoami"])
    lower = out.lower()
    if rc != 0 and _is_runtime_incompatible(out):
        return "runtime_incompatible", out.splitlines()[0][:160]
    if rc != 0:
        if any(tok in lower for tok in ("permission", "forbidden", "insufficient", "403", "scope")):
            return "insufficient_permissions", "render authenticated with insufficient permissions"
        return "unauthenticated", "render requires authentication (`render login`)"
    if "not authenticated" in lower or "run `render login`" in lower:
        return "unauthenticated", "render requires authentication (`render login`)"

    def _active_ws() -> tuple[int, str, str | None]:
        wrc, wout = _run_cli_probe([binary, "workspace", "current", "--output", "json"])
        wlow = wout.lower()
        if wrc != 0 or not wout or "no active workspace" in wlow or "workspace not set" in wlow or "no workspace" in wlow or wout.strip() in ("null", "{}"):
            return wrc or 1, wout, None
        label = wout.splitlines()[0][:80]
        try:
            parsed = json.loads(wout)
            if isinstance(parsed, dict):
                label = parsed.get("name") or parsed.get("id") or label
                if not parsed.get("id") and not parsed.get("name"):
                    return 1, wout, None
        except json.JSONDecodeError:
            pass
        return 0, wout, label

    wrc, _, ws_label = _active_ws()
    if wrc != 0:
        _, ws_list_out = _run_cli_probe([binary, "workspaces", "--confirm", "-o", "json"])
        workspaces: list[dict[str, Any]] = []
        try:
            parsed_ws = json.loads(ws_list_out)
            if isinstance(parsed_ws, list):
                workspaces = [w for w in parsed_ws if isinstance(w, dict) and w.get("id")]
        except json.JSONDecodeError:
            pass
        if allow_recovery and len(workspaces) == 1:
            wid = str(workspaces[0]["id"])
            _run_cli_probe([binary, "workspace", "set", wid, "--confirm"])
            wrc, _, ws_label = _active_ws()
        if wrc != 0:
            hint = (
                f" (1 unambiguous workspace available: {workspaces[0]['id']})"
                if len(workspaces) == 1
                else (f" ({len(workspaces)} workspaces available)" if workspaces else "")
            )
            return "workspace_required", f"Render workspace selection required; run 'render workspace set <id>'{hint}"

    src, sout = _run_cli_probe([binary, "services", "--confirm", "-o", "json"])
    slow = sout.lower()
    if src != 0:
        if any(tok in slow for tok in ("permission", "forbidden", "insufficient", "403", "scope")):
            return "insufficient_permissions", "render workspace set but lacks permission for service inventory"
        return "service_inventory_unavailable", f"Render workspace '{ws_label}' selected, but `render services` inventory failed"
    svc_detail = ""
    try:
        parsed_svcs = json.loads(sout)
        if isinstance(parsed_svcs, list):
            svc_detail = f", {len(parsed_svcs)} services"
    except json.JSONDecodeError:
        pass
    return "operational", f"render operational (workspace: {ws_label}{svc_detail})"


def _probe_cli_auth(spec: CLISpec, binary: str, *, allow_recovery: bool = False) -> tuple[str, str]:
    if spec.name == "oci":
        oci_cfg = Path("~/.oci/config").expanduser()
        if oci_cfg.is_file():
            return "operational", "OCI CLI config present"
        return "unauthenticated", "OCI CLI installed; ~/.oci/config not present"
    if spec.name == "render":
        return _probe_render_cli(binary, allow_recovery=allow_recovery)
    if not spec.auth_args:
        return "unauthenticated", "No auth probe defined"
    extra_env: dict[str, str] = {}
    if spec.name == "wrangler":
        xdg_cfg = Path("~/.config/.wrangler").expanduser()
        if xdg_cfg.is_dir():
            extra_env["XDG_CONFIG_HOME"] = str(Path("~/.config").expanduser())
    rc, out = _run_cli_probe([binary, *spec.auth_args], env=extra_env)
    lower = out.lower()
    if rc != 0 and _is_runtime_incompatible(out):
        return "runtime_incompatible", out.splitlines()[0][:160]
    if rc == 0:
        if spec.name == "gcloud":
            try:
                accounts = json.loads(out)
                if not accounts:
                    return "unauthenticated", "No active gcloud account"
            except json.JSONDecodeError:
                pass
            prc, pout = _run_cli_probe([binary, "config", "get-value", "project"], env=extra_env)
            if prc != 0 or not pout.strip() or pout.strip() == "(unset)":
                return "workspace_required", "gcloud authenticated; active project unset (`gcloud config set project <id>`)"
        if "not authenticated" in lower or "run `wrangler login`" in lower or "run `render login`" in lower:
            return "unauthenticated", f"{spec.name} is not authenticated"
        readiness_probes = {
            "gh": [binary, "api", "user", "--jq", ".login"],
            "turso": [binary, "db", "list"],
            "neonctl": [binary, "projects", "list"],
            "vercel": [binary, "projects", "ls"],
        }
        if spec.name in readiness_probes:
            rrc, rout = _run_cli_probe(readiness_probes[spec.name], env=extra_env)
            rlow = rout.lower()
            if rrc != 0:
                if any(tok in rlow for tok in ("permission", "forbidden", "insufficient", "403", "scope")):
                    return "insufficient_permissions", f"{spec.name} authenticated with insufficient permissions"
                if "not authenticated" in rlow or "unauthorized" in rlow or "401" in rlow:
                    return "unauthenticated", f"{spec.name} token rejected during functional check"
                return "service_inventory_unavailable", f"{spec.name} authenticated, but functional readiness probe failed"
        return "operational", f"{spec.name} authenticated and operational"
    if any(tok in lower for tok in ("permission", "forbidden", "insufficient", "403", "scope")):
        return "insufficient_permissions", f"{spec.name} authenticated with insufficient permissions"
    return "unauthenticated", f"{spec.name} requires authentication"


def check_cli_capabilities(names: list[str] | None = None, *, run_auth_check: bool = True) -> list[dict[str, Any]]:
    targets = names or list(CLI_SPECS.keys())
    return [check_cli_capability(name, run_auth_check=run_auth_check) for name in targets]


@dataclass
class CloudSyncResult:
    provider: str
    auth_state: str
    account_id: str | None = None
    account_name: str | None = None
    capabilities: list[str] = field(default_factory=list)
    missing_permissions: list[str] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    quotas: dict[str, Any] = field(default_factory=dict)
    expenditure: dict[str, Any] = field(default_factory=lambda: {"currency": "USD", "actual": "unknown", "estimated": "unknown"})
    error: str | None = None
    synced_at: str = field(default_factory=_utcnow)


class CloudProviderAdapter:
    provider: str = ""
    display_name: str = ""
    cli_name: str | None = None
    supports_live_sync: bool = False
    supported_operations: tuple[str, ...] = ("status", "discover")

    def detect_auth_state(self, config: dict[str, Any] | None = None) -> tuple[str, str]:
        if config and config.get("auth_state") == "revoked":
            return "revoked", "Provider connection was explicitly revoked"
        return "not_connected", "No provider credential configured"

    def sync(self, config: dict[str, Any] | None = None) -> CloudSyncResult:
        state, detail = self.detect_auth_state(config)
        return CloudSyncResult(
            provider=self.provider,
            auth_state=state,
            error=None if state == "connected" else detail,
        )

    def execute_operation(
        self, operation: str, arguments: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        raise ValueError(f"Operation '{operation}' is not supported for {self.provider}")


class CloudflareAdapter(CloudProviderAdapter):
    provider = "cloudflare"
    display_name = "Cloudflare"
    cli_name = "wrangler"
    supports_live_sync = True
    supported_operations = ("status", "discover", "dns_inspect", "tunnel_inspect", "deploy_pages")

    DEFAULT_TOKEN_PATH = Path("~/.config/coneale/cloudflare-api.token").expanduser()

    def _resolve_token(self, config: dict[str, Any] | None = None) -> str:
        return _resolve_central_secret(
            ("CLOUDFLARE_API_TOKEN",),
            ("cloudflare-api.token", "cloudflare.token"),
            config=config,
            user_paths=(self.DEFAULT_TOKEN_PATH, Path("~/.config/coneale/cloudflare-api.token").expanduser()),
        )

    def detect_auth_state(self, config: dict[str, Any] | None = None) -> tuple[str, str]:
        if config and config.get("auth_state") == "revoked":
            return "revoked", "Cloudflare connection revoked"
        token = self._resolve_token(config)
        if not token:
            return "not_connected", "No Cloudflare API token or Wrangler session configured"
        return "connected", "Cloudflare API token present"

    def sync(
        self,
        config: dict[str, Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> CloudSyncResult:
        if config and config.get("auth_state") == "revoked":
            return CloudSyncResult(provider=self.provider, auth_state="revoked", error="Connection revoked")
        token = self._resolve_token(config)
        if not token:
            return CloudSyncResult(
                provider=self.provider,
                auth_state="not_connected",
                error="Cloudflare API token not found",
            )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        owns_client = http_client is None
        client = http_client or httpx.Client(
            base_url="https://api.cloudflare.com/client/v4",
            timeout=httpx.Timeout(15.0, connect=5.0),
            trust_env=False,
        )
        try:
            verify = client.get("/user/tokens/verify", headers=headers)
            if verify.status_code in (401, 403):
                return CloudSyncResult(
                    provider=self.provider,
                    auth_state="expired",
                    error="Cloudflare API token is expired or rejected",
                )
            verify_data = verify.json()
            if not verify_data.get("success"):
                return CloudSyncResult(
                    provider=self.provider,
                    auth_state="expired",
                    error="Cloudflare token verification failed",
                )

            resources: list[dict[str, Any]] = []
            capabilities: list[str] = []
            missing_permissions: list[str] = []
            account_id: str | None = None
            account_name: str | None = None

            zones_resp = client.get("/zones", headers=headers).json()
            if zones_resp.get("success"):
                capabilities.append("zones:read")
                for zone in zones_resp.get("result", []):
                    zid = zone.get("id")
                    zname = zone.get("name")
                    acct = zone.get("account") or {}
                    account_id = account_id or acct.get("id")
                    account_name = account_name or acct.get("name")
                    resources.append(
                        {
                            "resource_id": f"cf:zone:{zid}",
                            "provider": self.provider,
                            "resource_type": "zone",
                            "name": zname,
                            "region": "global",
                            "health": "healthy" if zone.get("status") == "active" else "degraded",
                            "metadata": {"status": zone.get("status"), "account_id": acct.get("id")},
                        }
                    )
                    dns_resp = client.get(f"/zones/{zid}/dns_records?per_page=100", headers=headers).json()
                    if dns_resp.get("success"):
                        capabilities.append("dns:read")
                        for rec in dns_resp.get("result", []):
                            resources.append(
                                {
                                    "resource_id": f"cf:dns:{rec.get('id')}",
                                    "provider": self.provider,
                                    "resource_type": "dns_record",
                                    "name": rec.get("name"),
                                    "region": "global",
                                    "health": "healthy",
                                    "metadata": {
                                        "type": rec.get("type"),
                                        "content": rec.get("content"),
                                        "proxied": rec.get("proxied"),
                                        "zone_id": zid,
                                    },
                                }
                            )
                    else:
                        missing_permissions.append("dns:read")
            if account_id:
                tunnels_resp = client.get(
                    f"/accounts/{account_id}/cfd_tunnel?is_deleted=false", headers=headers
                ).json()
                if tunnels_resp.get("success"):
                    capabilities.append("tunnels:read")
                    for tun in tunnels_resp.get("result", []):
                        tstate = tun.get("status")
                        resources.append(
                            {
                                "resource_id": f"cf:tunnel:{tun.get('id')}",
                                "provider": self.provider,
                                "resource_type": "cloudflare_tunnel",
                                "name": tun.get("name"),
                                "region": "global",
                                "health": "healthy" if tstate == "healthy" else "degraded",
                                "metadata": {"status": tstate, "tunnel_id": tun.get("id")},
                            }
                        )
                else:
                    missing_permissions.append("tunnels:read")

                pages_resp = client.get(f"/accounts/{account_id}/pages/projects", headers=headers).json()
                if pages_resp.get("success"):
                    capabilities.append("pages:read")
                    for proj in pages_resp.get("result", []):
                        resources.append(
                            {
                                "resource_id": f"cf:pages:{proj.get('name')}",
                                "provider": self.provider,
                                "resource_type": "pages_project",
                                "name": proj.get("name"),
                                "region": "global",
                                "health": "healthy",
                                "metadata": {
                                    "subdomain": proj.get("subdomain"),
                                    "domains": proj.get("domains", []),
                                },
                            }
                        )
                else:
                    missing_permissions.append("pages:read")

                workers_resp = client.get(f"/accounts/{account_id}/workers/scripts", headers=headers).json()
                if workers_resp.get("success"):
                    capabilities.append("workers:read")
                    for script in workers_resp.get("result", []):
                        sname = script.get("id") or script.get("name")
                        if sname:
                            resources.append(
                                {
                                    "resource_id": f"cf:worker:{sname}",
                                    "provider": self.provider,
                                    "resource_type": "worker_script",
                                    "name": sname,
                                    "region": "global",
                                    "health": "healthy",
                                    "metadata": {"modified_on": script.get("modified_on")},
                                }
                            )
                else:
                    missing_permissions.append("workers:read")

            auth_state = (
                "insufficient_permissions"
                if missing_permissions and any(p in missing_permissions for p in ("pages:read", "workers:read"))
                else "connected"
            )
            return CloudSyncResult(
                provider=self.provider,
                auth_state=auth_state,
                account_id=account_id,
                account_name=account_name or "unknown",
                capabilities=sorted(set(capabilities)),
                missing_permissions=sorted(set(missing_permissions)),
                resources=resources,
                quotas={"free_tier_note": "Cloudflare Pages/DNS free tier limits apply; exact quota unknown via zone token"},
                error=(
                    "Token verified for DNS/Tunnels but lacks Cloudflare Pages scope"
                    if auth_state == "insufficient_permissions"
                    else None
                ),
            )
        except httpx.HTTPError as exc:
            return CloudSyncResult(
                provider=self.provider,
                auth_state="unavailable",
                error=f"Cloudflare API unreachable: {type(exc).__name__}",
            )
        finally:
            if owns_client:
                client.close()

    def execute_operation(
        self,
        operation: str,
        arguments: dict[str, Any],
        config: dict[str, Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        if operation == "discover":
            res = self.sync(config, http_client=http_client)
            return {
                "provider": self.provider,
                "operation": operation,
                "status": res.auth_state,
                "resources": res.resources,
                "error": res.error,
            }
        if operation == "recover":
            binary, on_path = _find_cli_binary(CLI_SPECS["render"])
            cli_result: dict[str, Any] = {"cli": "render", "status": "missing" if not binary else "found"}
            if binary and on_path:
                st, detail = _probe_render_cli(binary, allow_recovery=True)
                cli_result = {"cli": "render", "status": st, "detail": detail}
            elif binary:
                st, detail = _probe_render_cli(binary, allow_recovery=True)
                cli_result = {"cli": "render", "status": st, "detail": detail, "on_path": False}
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "succeeded" if cli_result.get("status") == "operational" or self._api_key(config) else cli_result.get("status", "failed"),
                "cli_readiness": cli_result,
            }
        if operation != "deploy_pages":
            return super().execute_operation(operation, arguments, config)
        project_name = str(arguments.get("project_name", "")).strip()
        directory = str(arguments.get("directory", "")).strip()
        branch = str(arguments.get("branch", "main")).strip() or "main"
        if not project_name or not directory:
            raise ValueError("deploy_pages requires project_name and directory")
        dir_path = Path(directory).expanduser().resolve()
        if not dir_path.is_dir():
            raise ValueError(f"Deployment directory does not exist: {directory}")
        cli = check_cli_capability("wrangler")
        token = self._resolve_token(config)
        if cli["status"] != "operational" and not token:
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "authorization_required",
                "error": "Cloudflare Pages deployment requires authenticated wrangler or a Pages-scoped CLOUDFLARE_API_TOKEN",
            }
        binary = cli["path"] or shutil.which("wrangler")
        if not binary:
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "missing_cli",
                "error": "wrangler CLI is not installed",
            }
        env = dict(os.environ)
        if token:
            env["CLOUDFLARE_API_TOKEN"] = token
        elif Path("~/.config/.wrangler").expanduser().is_dir():
            env["XDG_CONFIG_HOME"] = str(Path("~/.config").expanduser())
        proc = subprocess.run(
            [binary, "pages", "deploy", str(dir_path), "--project-name", project_name, "--branch", branch],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=300,
            check=False,
            env=env,
        )
        out = (proc.stdout or "")[-4000:]
        if proc.returncode != 0:
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "failed",
                "returncode": proc.returncode,
                "output": out,
            }
        return {
            "provider": self.provider,
            "operation": operation,
            "status": "succeeded",
            "returncode": 0,
            "project_name": project_name,
            "output": out,
        }


class GitHubAdapter(CloudProviderAdapter):
    provider = "github"
    display_name = "GitHub"
    cli_name = "gh"
    supports_live_sync = True
    supported_operations = ("status", "discover", "repo_list", "workflow_runs")

    def _resolve_token(self, config: dict[str, Any] | None = None) -> str:
        return _resolve_central_secret(
            ("GH_TOKEN", "GITHUB_TOKEN"),
            ("github-token", "github.token"),
            config=config,
            user_paths=(Path("~/.config/coneale/github-token").expanduser(),),
        )

    def detect_auth_state(self, config: dict[str, Any] | None = None, *, run_cli_probe: bool = False) -> tuple[str, str]:
        if config and config.get("auth_state") == "revoked":
            return "revoked", "GitHub connection revoked"
        if self._resolve_token(config):
            return "connected", "GitHub API token configured"
        hosts_file = Path("~/.config/gh/hosts.yml").expanduser()
        if hosts_file.is_file():
            return "connected", f"GitHub CLI hosts configuration present at {hosts_file}"
        if not run_cli_probe:
            binary, _ = _find_cli_binary(CLI_SPECS["gh"])
            return ("authorization_required", "GitHub CLI present; configure central token or login check" if binary else "GitHub CLI not installed; configure central github-token")
        cli = check_cli_capability("gh")
        if cli["status"] == "operational":
            return "connected", cli["detail"]
        if cli["status"] in ("missing", "off_path", "unauthenticated"):
            return "authorization_required", cli["detail"]
        return "insufficient_permissions", cli["detail"]

    def sync(
        self,
        config: dict[str, Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> CloudSyncResult:
        if config and config.get("auth_state") == "revoked":
            return CloudSyncResult(provider=self.provider, auth_state="revoked", error="Connection revoked")
        token = self._resolve_token(config)
        if token:
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            owns_client = http_client is None
            client = http_client or httpx.Client(
                base_url="https://api.github.com",
                timeout=httpx.Timeout(15.0, connect=5.0),
                trust_env=False,
            )
            try:
                user_resp = client.get("/user", headers=headers)
                if user_resp.status_code in (401, 403):
                    return CloudSyncResult(
                        provider=self.provider,
                        auth_state="expired" if user_resp.status_code == 401 else "insufficient_permissions",
                        error=f"GitHub API returned HTTP {user_resp.status_code}",
                    )
                user_resp.raise_for_status()
                account = str((user_resp.json() or {}).get("login") or "unknown")
                repos_resp = client.get("/user/repos?per_page=30&sort=updated", headers=headers)
                resources: list[dict[str, Any]] = []
                if repos_resp.status_code == 200:
                    for repo in repos_resp.json():
                        name = repo.get("full_name") or repo.get("name")
                        resources.append(
                            {
                                "resource_id": f"gh:repo:{name}",
                                "provider": self.provider,
                                "resource_type": "repository",
                                "name": name,
                                "region": "global",
                                "health": "healthy",
                                "metadata": {
                                    "url": repo.get("html_url") or repo.get("url"),
                                    "private": repo.get("private"),
                                    "updated_at": repo.get("updated_at"),
                                },
                            }
                        )
                return CloudSyncResult(
                    provider=self.provider,
                    auth_state="connected",
                    account_id=account,
                    account_name=account,
                    capabilities=["repo:read", "workflow:read"],
                    resources=resources,
                )
            except httpx.HTTPError as exc:
                return CloudSyncResult(
                    provider=self.provider,
                    auth_state="unavailable",
                    error=f"GitHub API error: {type(exc).__name__}",
                )
            finally:
                if owns_client:
                    client.close()
        state, detail = self.detect_auth_state(config, run_cli_probe=True)
        if state != "connected":
            return CloudSyncResult(provider=self.provider, auth_state=state, error=detail)
        rc, user_out = _run_cli_probe(["gh", "api", "user", "--jq", ".login"])
        account = user_out.strip() if rc == 0 and user_out.strip() else "unknown"
        rc_repos, repos_out = _run_cli_probe(
            ["gh", "repo", "list", "--limit", "30", "--json", "name,url,isPrivate,updatedAt"]
        )
        resources = []
        if rc_repos == 0 and repos_out:
            try:
                for repo in json.loads(repos_out):
                    resources.append(
                        {
                            "resource_id": f"gh:repo:{repo.get('name')}",
                            "provider": self.provider,
                            "resource_type": "repository",
                            "name": repo.get("name"),
                            "region": "global",
                            "health": "healthy",
                            "metadata": {
                                "url": repo.get("url"),
                                "private": repo.get("isPrivate"),
                                "updated_at": repo.get("updatedAt"),
                            },
                        }
                    )
            except json.JSONDecodeError:
                pass
        return CloudSyncResult(
            provider=self.provider,
            auth_state="connected",
            account_id=account,
            account_name=account,
            capabilities=["repo:read", "workflow:read"],
            resources=resources,
        )


class RenderAdapter(CloudProviderAdapter):
    provider = "render"
    display_name = "Render"
    cli_name = "render"
    supports_live_sync = True
    supported_operations = ("status", "discover", "service_logs", "recover", "deploy", "rollback")

    def _api_key(self, config: dict[str, Any] | None = None) -> str:
        key = _resolve_central_secret(
            ("RENDER_API_KEY",),
            ("render-api.key", "render.key"),
            config=config,
            user_paths=(Path("~/.config/coneale/render-api.key").expanduser(),),
        )
        if key:
            return key
        cli_yaml = Path("~/.render/cli.yaml").expanduser()
        raw_yaml = _read_secret_file(cli_yaml)
        if raw_yaml:
            for line in raw_yaml.splitlines():
                stripped = line.strip()
                if stripped.startswith(("api_key:", "apiKey:", "key:")):
                    candidate = stripped.split(":", 1)[1].strip().strip("\"'")
                    if candidate:
                        return candidate
        return ""

    def detect_auth_state(self, config: dict[str, Any] | None = None, *, run_cli_probe: bool = False) -> tuple[str, str]:
        if config and config.get("auth_state") == "revoked":
            return "revoked", "Render connection revoked"
        if self._api_key(config):
            return "connected", "Render API key configured"
        if not run_cli_probe:
            return "authorization_required", "Render CLI/API requires `render login` or scoped RENDER_API_KEY"
        cli = check_cli_capability("render")
        if cli["status"] == "operational":
            return "connected", cli["detail"]
        return "authorization_required", "Render CLI/API requires `render login` or scoped RENDER_API_KEY"

    def sync(
        self, config: dict[str, Any] | None = None, http_client: httpx.Client | None = None
    ) -> CloudSyncResult:
        state, detail = self.detect_auth_state(config)
        key = self._api_key(config)
        if not key:
            return CloudSyncResult(provider=self.provider, auth_state=state, error=detail)
        owns_client = http_client is None
        client = http_client or httpx.Client(
            base_url="https://api.render.com/v1",
            timeout=httpx.Timeout(15.0, connect=5.0),
            trust_env=False,
        )
        try:
            resp = client.get("/services?limit=50", headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
            if resp.status_code in (401, 403):
                return CloudSyncResult(
                    provider=self.provider,
                    auth_state="expired" if resp.status_code == 401 else "insufficient_permissions",
                    error=f"Render API returned HTTP {resp.status_code}",
                )
            resp.raise_for_status()
            resources = []
            for entry in resp.json():
                svc = entry.get("service") or entry
                resources.append(
                    {
                        "resource_id": f"render:service:{svc.get('id')}",
                        "provider": self.provider,
                        "resource_type": "service",
                        "name": svc.get("name"),
                        "region": svc.get("region") or "unknown",
                        "health": "degraded" if svc.get("suspended") == "suspended" else "healthy",
                        "metadata": {"type": svc.get("type"), "suspended": svc.get("suspended")},
                    }
                )
            return CloudSyncResult(
                provider=self.provider,
                auth_state="connected",
                capabilities=["services:read", "deployments:read"],
                resources=resources,
            )
        except httpx.HTTPError as exc:
            return CloudSyncResult(provider=self.provider, auth_state="unavailable", error=f"Render API error: {type(exc).__name__}")
        finally:
            if owns_client:
                client.close()

    def execute_operation(
        self,
        operation: str,
        arguments: dict[str, Any],
        config: dict[str, Any] | None = None,
        http_client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        if operation == "discover":
            res = self.sync(config, http_client=http_client)
            return {
                "provider": self.provider,
                "operation": operation,
                "status": res.auth_state,
                "resources": res.resources,
                "error": res.error,
            }
        if operation == "recover":
            binary, on_path = _find_cli_binary(CLI_SPECS["render"])
            cli_result: dict[str, Any] = {"cli": "render", "status": "missing" if not binary else "found"}
            if binary and on_path:
                st, detail = _probe_render_cli(binary, allow_recovery=True)
                cli_result = {"cli": "render", "status": st, "detail": detail}
            elif binary:
                st, detail = _probe_render_cli(binary, allow_recovery=True)
                cli_result = {"cli": "render", "status": st, "detail": detail, "on_path": False}
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "succeeded" if cli_result.get("status") == "operational" or self._api_key(config) else cli_result.get("status", "failed"),
                "cli_readiness": cli_result,
            }
        if operation not in ("service_logs", "deploy", "rollback"):
            return super().execute_operation(operation, arguments, config)
        service_id = str(arguments.get("service_id", "")).strip()
        if not service_id:
            raise ValueError(f"{operation} requires service_id")
        key = self._api_key(config)
        if not key:
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "authorization_required",
                "error": "Render operation requires `render login` or scoped RENDER_API_KEY",
            }
        owns_client = http_client is None
        client = http_client or httpx.Client(
            base_url="https://api.render.com/v1",
            timeout=httpx.Timeout(20.0, connect=5.0),
            trust_env=False,
        )
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        try:
            if operation == "service_logs":
                resp = client.get(f"/services/{service_id}/logs?limit=100", headers=headers)
            elif operation == "deploy":
                resp = client.post(
                    f"/services/{service_id}/deploys",
                    headers=headers,
                    json={"clearCache": "do_not_clear"},
                )
            else:
                deploy_id = str(arguments.get("deploy_id", "")).strip()
                if not deploy_id:
                    raise ValueError("rollback requires deploy_id")
                resp = client.post(
                    f"/services/{service_id}/deploys",
                    headers=headers,
                    json={"deployId": deploy_id},
                )
            if resp.status_code in (401, 403):
                return {
                    "provider": self.provider,
                    "operation": operation,
                    "status": "expired" if resp.status_code == 401 else "insufficient_permissions",
                    "error": f"Render API returned HTTP {resp.status_code}",
                }
            resp.raise_for_status()
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "succeeded",
                "service_id": service_id,
                "data": resp.json() if resp.content else {},
            }
        except httpx.HTTPError as exc:
            return {
                "provider": self.provider,
                "operation": operation,
                "status": "failed",
                "error": f"Render API error: {type(exc).__name__}",
            }
        finally:
            if owns_client:
                client.close()


class _CLIBackedProviderAdapter(CloudProviderAdapter):
    def __init__(
        self,
        provider: str,
        display_name: str,
        cli_name: str,
        config_paths: tuple[str, ...],
        *,
        env_vars: tuple[str, ...] = (),
        central_files: tuple[str, ...] = (),
    ):
        self.provider = provider
        self.display_name = display_name
        self.cli_name = cli_name
        self.config_paths = config_paths
        self.env_vars = env_vars
        self.central_files = central_files

    def detect_auth_state(self, config: dict[str, Any] | None = None, *, run_cli_probe: bool = False) -> tuple[str, str]:
        if config and config.get("auth_state") == "revoked":
            return "revoked", f"{self.display_name} connection revoked"
        if _resolve_central_secret(self.env_vars, self.central_files, config=config):
            return "connected", f"{self.display_name} central credential configured"
        for raw_path in self.config_paths:
            p = Path(raw_path).expanduser()
            if p.exists():
                return "connected", f"{self.display_name} configuration present at {p}"
        if not run_cli_probe:
            binary, _ = _find_cli_binary(CLI_SPECS[self.cli_name])
            if binary:
                return "authorization_required", f"{self.cli_name} installed at {binary}; authentication required"
            return "not_connected", f"{self.cli_name} is not installed"
        cli = check_cli_capability(self.cli_name)
        if cli["status"] == "operational":
            return "connected", cli["detail"]
        if cli["status"] == "insufficient_permissions":
            return "insufficient_permissions", cli["detail"]
        if cli["status"] == "unauthenticated":
            return "authorization_required", cli["detail"]
        return "not_connected", cli["detail"]


class OCIAdapter(_CLIBackedProviderAdapter):
    def __init__(self):
        super().__init__(
            "oci",
            "Oracle Cloud Infrastructure",
            "oci",
            ("~/.oci/config",),
            env_vars=("OCI_CLI_CONFIG_FILE",),
            central_files=("oci-config", "oci.conf"),
        )


class GCPAdapter(_CLIBackedProviderAdapter):
    def __init__(self):
        super().__init__(
            "gcp",
            "Google Cloud Platform",
            "gcloud",
            ("~/.config/gcloud/credentials.db",),
            env_vars=("GOOGLE_APPLICATION_CREDENTIALS",),
            central_files=("gcp-sa.json", "gcloud-credentials.json"),
        )


class VercelAdapter(_CLIBackedProviderAdapter):
    def __init__(self):
        super().__init__(
            "vercel",
            "Vercel",
            "vercel",
            ("~/.local/share/com.vercel.cli/auth.json", "~/.config/vercel/auth.json"),
            env_vars=("VERCEL_TOKEN",),
            central_files=("vercel-token", "vercel.token"),
        )


class TursoAdapter(_CLIBackedProviderAdapter):
    def __init__(self):
        super().__init__(
            "turso",
            "Turso",
            "turso",
            ("~/.config/turso/settings.json",),
            env_vars=("TURSO_API_TOKEN",),
            central_files=("turso-token", "turso.token"),
        )


class NeonAdapter(_CLIBackedProviderAdapter):
    def __init__(self):
        super().__init__(
            "neon",
            "Neon",
            "neonctl",
            ("~/.config/neonctl/credentials.json",),
            env_vars=("NEON_API_KEY",),
            central_files=("neon-api.key", "neon.key"),
        )


class LightningAdapter(CloudProviderAdapter):
    provider="lightning"
    display_name="Lightning.ai"
    cli_name="lightning"
    supports_live_sync=True

    def detect_auth_state(self,config=None):
        if config and config.get("auth_state")=="revoked":return "revoked","Provider access revoked"
        from control_plane.cloud.lightning import Bridge
        try:
            Bridge().call("auth_status")
            return "connected","Oracle owner CLI authorized; free execution eligibility is checked separately"
        except (OSError,ValueError,RuntimeError) as exc:
            return ("authorization_required" if "login_required" in str(exc) else "unavailable"),"Oracle Lightning bridge requires authentication or provider recovery"

    def sync(self,config=None):
        state,detail=self.detect_auth_state(config)
        if state!="connected":return CloudSyncResult(provider=self.provider,auth_state=state,error=detail)
        from control_plane.cloud.lightning import Bridge
        try:
            status=Bridge().call("status")
            return CloudSyncResult(provider=self.provider,auth_state=state,resources=[{"resource_id":status['studio_id'],"resource_type":"studio","name":"scratch-studio-devbox","health":status['status'],"metadata":{"managed_node":"lightning-01","free_eligibility":"unverified","gpu_verified":False}}])
        except (OSError,ValueError,RuntimeError):return CloudSyncResult(provider=self.provider,auth_state="unavailable",error="Studio discovery is unavailable; no start attempted")


_ADAPTERS: dict[str, CloudProviderAdapter] = {}


def register_adapter(adapter: CloudProviderAdapter) -> None:
    if not adapter.provider:
        raise ValueError("Adapter must specify a non-empty provider id")
    _ADAPTERS[adapter.provider] = adapter


def get_adapter(provider: str) -> CloudProviderAdapter:
    if provider not in _ADAPTERS:
        raise KeyError(f"Unsupported cloud provider: {provider}")
    return _ADAPTERS[provider]


def list_adapters() -> list[CloudProviderAdapter]:
    return list(_ADAPTERS.values())


for _default_adapter in (
    LightningAdapter(),
    OCIAdapter(),
    GCPAdapter(),
    CloudflareAdapter(),
    RenderAdapter(),
    VercelAdapter(),
    GitHubAdapter(),
    TursoAdapter(),
    NeonAdapter(),
):
    register_adapter(_default_adapter)

SUPPORTED_PROVIDERS = tuple(_ADAPTERS.keys())
