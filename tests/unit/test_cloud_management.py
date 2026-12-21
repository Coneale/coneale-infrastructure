"""Unit and API tests for Phase 2 central cloud management."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.cloud.registry import (
    SUPPORTED_PROVIDERS,
    CloudProviderAdapter,
    CloudflareAdapter,
    check_cli_capability,
    register_adapter,
)
from control_plane.storage import get_store
from personal_ai_api.auth import middleware
from personal_ai_api.server.app import app


def test_supported_cloud_providers_and_extensibility():
    assert set(SUPPORTED_PROVIDERS) == {
        "lightning",
        "oci",
        "gcp",
        "cloudflare",
        "render",
        "vercel",
        "github",
        "turso",
        "neon",
    }

    class CustomAdapter(CloudProviderAdapter):
        provider = "flyio-test"
        display_name = "Fly.io Test"

    register_adapter(CustomAdapter())


def test_cli_capability_states(monkeypatch, tmp_path):
    import control_plane.cloud.registry as reg

    # Missing CLI
    monkeypatch.setattr(reg, "_find_cli_binary", lambda spec: (None, False))
    res_missing = check_cli_capability("gcloud")
    assert res_missing["status"] == "missing"

    # Off-PATH CLI
    fake_bin = tmp_path / "wrangler"
    fake_bin.write_text("#!/bin/sh\n")
    monkeypatch.setattr(reg, "_find_cli_binary", lambda spec: (str(fake_bin), False))
    monkeypatch.setattr(reg, "_run_cli_probe", lambda argv, env=None: (0, "4.171.0"))
    res_off_path = check_cli_capability("wrangler")
    assert res_off_path["status"] == "off_path"
    assert res_off_path["version"] == "4.171.0"

    # Unauthenticated CLI
    monkeypatch.setattr(reg, "_find_cli_binary", lambda spec: ("/usr/local/bin/render", True))
    monkeypatch.setattr(reg, "_run_cli_probe", lambda argv, env=None: (1, "run `render login` to authenticate"))
    res_unauth = check_cli_capability("render")
    assert res_unauth["status"] == "unauthenticated"

    # Insufficient permissions CLI
    monkeypatch.setattr(reg, "_run_cli_probe", lambda argv, env=None: (1, "403 Forbidden: insufficient permissions"))
    res_perm = check_cli_capability("render")
    assert res_perm["status"] == "insufficient_permissions"

    # Operational CLI
    monkeypatch.setattr(reg, "_run_cli_probe", lambda argv, env=None: (0, "Logged in as owner"))
    res_ok = check_cli_capability("gh")
    assert res_ok["status"] == "operational"


def test_cloudflare_sync_distinguishes_dns_tunnels_and_missing_pages_scope(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-test-token")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/user/tokens/verify"):
            return httpx.Response(200, json={"success": True, "result": {"status": "active"}})
        if path.endswith("/zones"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "result": [{"id": "zone-1", "name": "bchbenjamin.in", "status": "active", "account": {"id": "acct-1"}}],
                },
            )
        if path.endswith("/zones/zone-1/dns_records"):
            return httpx.Response(
                200,
                json={"success": True, "result": [{"id": "dns-1", "name": "coneale.bchbenjamin.in", "type": "AAAA", "content": "100::", "proxied": True}]},
            )
        if path.endswith("/cfd_tunnel"):
            return httpx.Response(
                200,
                json={"success": True, "result": [{"id": "tun-1", "name": "coneale-oracle-ingress", "status": "healthy"}]},
            )
        if path.endswith("/pages/projects"):
            return httpx.Response(403, json={"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
        if path.endswith("/workers/scripts"):
            return httpx.Response(200, json={"success": True, "result": [{"id": "coneale-admin", "modified_on": "2026-12-17T00:00:00Z"}]})
        raise AssertionError(f"Unexpected path {path}")

    client = httpx.Client(base_url="https://api.cloudflare.com/client/v4", transport=httpx.MockTransport(handler))
    result = CloudflareAdapter().sync(http_client=client)
    client.close()
    assert result.auth_state == "insufficient_permissions"
    assert "pages:read" in result.missing_permissions
    assert "workers:read" in result.capabilities
    assert len(result.resources) == 4


def test_cloud_api_routes_permissions_and_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "cloud.sqlite3"))
    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-cloud", "admin", "owner", ADMIN_SCOPES)
    ext_token = store.issue_token("ext-cloud", "external-brain", "owner", {"nodes:read"})
    try:
        with TestClient(app) as client:
            h_admin = {"Authorization": f"Bearer {admin_token}"}
            h_ext = {"Authorization": f"Bearer {ext_token}"}

            providers = client.get("/v1/cloud/providers", headers=h_admin)
            assert providers.status_code == 200
            assert providers.json()["count"] >= 8

            cli_res = client.get("/v1/cloud/cli-status?run_auth_check=false", headers=h_admin)
            assert cli_res.status_code == 200
            assert len(cli_res.json()["clis"]) == 9

            # Sensitive cloud operations require confirmation and forbid external-brain
            assert (
                client.post(
                    "/v1/cloud/operations",
                    headers=h_admin,
                    json={"provider": "cloudflare", "operation": "deploy_pages", "confirmed": False},
                ).status_code
                == 409
            )
            assert (
                client.post(
                    "/v1/cloud/operations",
                    headers=h_ext,
                    json={"provider": "cloudflare", "operation": "deploy_pages", "confirmed": True},
                ).status_code
                == 403
            )
            # Revocation persists and clears resources
            rev = client.post("/v1/cloud/providers/render/revoke", headers=h_admin)
            assert rev.status_code == 200
            assert rev.json()["auth_state"] == "revoked"

            # Aggregated worker CLI capabilities merge into /v1/cloud/cli-status
            store.register_node({"node_id": "pi5", "hostname": "raspberrypi", "architecture": "aarch64", "ram_mb": 4096, "tier": "primary_worker"}, "tok")
            store.heartbeat("pi5", {"cli_capabilities": [{"cli": "wrangler", "provider": "cloudflare", "status": "unauthenticated", "installation_scope": "execution_helper", "path": "/home/bchbenjamin/.local/bin/wrangler", "version": "4.171.0"}]})
            merged_cli = client.get("/v1/cloud/cli-status?run_auth_check=false", headers=h_admin).json()
            assert "pi5" in merged_cli["worker_clis"]
            wr = next(c for c in merged_cli["clis"] if c["cli"] == "wrangler")
            assert wr["node_id"] == "pi5" and wr["availability_scope"] == "execution_helper"
    finally:
        middleware.token_manager.store = prev


def test_render_adapter_service_logs_and_cli_yaml(monkeypatch, tmp_path):
    from control_plane.cloud.registry import RenderAdapter

    render_dir = tmp_path / ".render"
    render_dir.mkdir()
    (render_dir / "cli.yaml").write_text("api_key: rnd_test_yaml_key\n")
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/services"):
            return httpx.Response(200, json=[{"service": {"id": "srv-1", "name": "ai-agent", "region": "oregon", "suspended": "not_suspended"}}])
        if request.url.path.endswith("/services/srv-1/logs"):
            return httpx.Response(200, json={"logs": ["started"]})
        raise AssertionError(f"Unexpected path {request.url.path}")

    client = httpx.Client(base_url="https://api.render.com/v1", transport=httpx.MockTransport(handler))
    try:
        adapter = RenderAdapter()
        state, _ = adapter.detect_auth_state()
        assert state == "connected"
        logs_res = adapter.execute_operation("service_logs", {"service_id": "srv-1"}, http_client=client)
        assert logs_res["status"] == "succeeded" and logs_res["data"] == {"logs": ["started"]}
    finally:
        client.close()


def test_central_cloud_credentials_and_github_rest_sync_when_pi_is_offline(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from control_plane.cloud.registry import GitHubAdapter, NeonAdapter

    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "central-cloud.sqlite3"))
    cloud_dir = tmp_path / "etc-cloud"
    cloud_dir.mkdir()
    (cloud_dir / "github-token").write_text("ghp_central_oracle_token\n")
    (cloud_dir / "cloudflare-api.token").write_text("cf_central_oracle_token\n")
    (cloud_dir / "neon-api.key").write_text("neon_central_oracle_key\n")
    monkeypatch.setenv("CONEALE_CLOUD_CREDENTIALS_DIR", str(cloud_dir))
    for var in ("GH_TOKEN", "GITHUB_TOKEN", "CLOUDFLARE_API_TOKEN", "NEON_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))

    # Symlink credentials must never be trusted.
    symlink_dir = tmp_path / "etc-cloud-sym"
    symlink_dir.mkdir()
    target = tmp_path / "secret.txt"
    target.write_text("should-not-read\n")
    (symlink_dir / "github-token").symlink_to(target)
    monkeypatch.setenv("CONEALE_CLOUD_CREDENTIALS_DIR", str(symlink_dir))
    assert GitHubAdapter()._resolve_token() == ""
    monkeypatch.setenv("CONEALE_CLOUD_CREDENTIALS_DIR", str(cloud_dir))

    assert NeonAdapter().detect_auth_state()[0] == "connected"

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "bchbenjamin"})
        if request.url.path == "/user/repos":
            return httpx.Response(
                200,
                json=[{"full_name": "bchbenjamin/coneale-infrastructure", "private": False, "html_url": "https://github.com/bchbenjamin/coneale-infrastructure", "updated_at": "2026-12-17T00:00:00Z"}],
            )
        raise AssertionError(f"Unexpected GitHub path {request.url.path}")

    gh_client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(gh_handler))
    try:
        gh_res = GitHubAdapter().sync(http_client=gh_client)
        assert gh_res.auth_state == "connected"
        assert gh_res.account_id == "bchbenjamin"
        assert len(gh_res.resources) == 1
        assert gh_res.resources[0]["name"] == "bchbenjamin/coneale-infrastructure"
    finally:
        gh_client.close()

    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    admin_token = store.issue_token("admin-central", "admin", "owner", ADMIN_SCOPES)
    # Register pi5 and force it offline (stale heartbeat) to verify central independence.
    store.register_node({"node_id": "pi5", "hostname": "raspberrypi", "architecture": "aarch64", "ram_mb": 4096, "tier": "primary_worker"}, "tok")
    stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with store.connect() as db:
        db.execute("UPDATE nodes SET last_seen=? WHERE node_id='pi5'", (stale,))
    try:
        with TestClient(app) as client:
            h = {"Authorization": f"Bearer {admin_token}"}
            nodes = client.get("/v1/nodes", headers=h).json()["nodes"]
            assert next(n for n in nodes if n["node_id"] == "pi5")["status"] == "offline"
            providers = {p["provider"]: p for p in client.get("/v1/cloud/providers", headers=h).json()["providers"]}
            assert providers["cloudflare"]["auth_state"] == "connected"
            assert providers["github"]["auth_state"] == "connected"
            assert providers["neon"]["auth_state"] == "connected"
            assert client.post("/v1/context/workflows/wf-oracle-only", headers=h, json={"revision": 0, "objective": "Central Oracle step", "status": "running"}).status_code == 200
            assert client.get("/v1/context/workflows/wf-oracle-only", headers=h).status_code == 200
    finally:
        middleware.token_manager.store = prev


def test_runtime_incompatible_node_classification_and_extra_bin_discovery(monkeypatch, tmp_path):
    import control_plane.cloud.registry as reg

    fake_home = tmp_path / "home"
    node_bin = fake_home / ".local" / "opt" / "node-v22.16.0-linux-arm64" / "bin"
    node_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    discovered = reg._discover_extra_bin_dirs()
    assert str(node_bin) in discovered and discovered[0] == str(node_bin)

    monkeypatch.setattr(reg, "_find_cli_binary", lambda spec: ("/usr/local/bin/wrangler", True))
    monkeypatch.setattr(
        reg,
        "_run_cli_probe",
        lambda argv, env=None: (1, "Wrangler requires at least Node.js v22.12.0. You are using v20.19.2."),
    )
    res = reg.check_cli_capability("wrangler")
    assert res["status"] == "runtime_incompatible"
    assert "v22.12.0" in res["detail"]


def test_render_functional_readiness_states_and_single_workspace_recovery(monkeypatch):
    import control_plane.cloud.registry as reg

    monkeypatch.setattr(reg, "_find_cli_binary", lambda spec: ("/home/u/.local/bin/render", True))

    # 1. Authenticated, workspace missing, 1 unambiguous workspace -> workspace_required in read probe
    def probe_ws_missing(argv, env=None):
        if argv[1:2] == ["--version"]:
            return (0, "render v2.44.0")
        if argv[1:2] == ["whoami"]:
            return (0, "bchbenjamin@gmail.com")
        if argv[1:3] == ["workspace", "current"]:
            return (1, "No active workspace selected. Run `render workspace set`.")
        if argv[1:2] == ["workspaces"]:
            return (0, '[{"id":"tea-only-1","name":"My Workspace"}]')
        raise AssertionError(f"Unexpected probe {argv}")

    monkeypatch.setattr(reg, "_run_cli_probe", probe_ws_missing)
    res_ws = reg.check_cli_capability("render")
    assert res_ws["status"] == "workspace_required"
    assert "tea-only-1" in res_ws["detail"]

    # 2. Automatic single-workspace recovery via RenderAdapter.execute_operation("recover")
    ws_selected = False

    def probe_recover(argv, env=None):
        nonlocal ws_selected
        if argv[1:2] == ["whoami"]:
            return (0, "bchbenjamin@gmail.com")
        if argv[1:3] == ["workspace", "current"]:
            return (0, '{"id":"tea-only-1","name":"My Workspace"}') if ws_selected else (1, "workspace not set")
        if argv[1:2] == ["workspaces"]:
            return (0, '[{"id":"tea-only-1","name":"My Workspace"}]')
        if argv[1:3] == ["workspace", "set"]:
            assert argv[3] == "tea-only-1"
            ws_selected = True
            return (0, "Workspace set")
        if argv[1:2] == ["services"]:
            return (0, '[{"service":{"id":"srv-1","name":"portfolio-api"}}]')
        raise AssertionError(f"Unexpected probe {argv}")

    monkeypatch.setattr(reg, "_run_cli_probe", probe_recover)
    rec = reg.RenderAdapter().execute_operation("recover", {})
    assert rec["status"] == "succeeded"
    assert rec["cli_readiness"]["status"] == "operational"

    # 3. Workspace selected, but `render services` inventory probe fails -> service_inventory_unavailable
    monkeypatch.setattr(
        reg,
        "_run_cli_probe",
        lambda argv, env=None: (0, '{"id":"tea-only-1","name":"My Workspace"}') if argv[1] in ("--version", "whoami", "workspace") else (1, "upstream 502"),
    )
    res_svc_fail = reg.check_cli_capability("render")
    assert res_svc_fail["status"] == "service_inventory_unavailable"


def test_cloud_summary_skips_redundant_writes_on_unchanged_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_DB_PATH", str(tmp_path / "cloud-summary-cache.sqlite3"))
    store = get_store()
    prev = middleware.token_manager.store
    middleware.token_manager.store = store
    token = store.issue_token("cli-cloud-read", "cli", "owner", {"nodes:read"})
    upsert_calls = 0
    list_node_calls = 0
    orig_upsert = store.upsert_cloud_provider
    orig_list_nodes = store.list_nodes

    def counted_upsert(*args, **kwargs):
        nonlocal upsert_calls
        upsert_calls += 1
        return orig_upsert(*args, **kwargs)

    def counted_list_nodes(*args, **kwargs):
        nonlocal list_node_calls
        list_node_calls += 1
        return orig_list_nodes(*args, **kwargs)

    monkeypatch.setattr(store, "upsert_cloud_provider", counted_upsert)
    monkeypatch.setattr(store, "list_nodes", counted_list_nodes)
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {token}"}
            r1 = client.get("/v1/cloud/summary", headers=headers)
            assert r1.status_code == 200
            first_upserts = upsert_calls
            assert first_upserts == r1.json()["providers_total"]
            assert list_node_calls == 1

            upsert_calls = 0
            list_node_calls = 0
            r2 = client.get("/v1/cloud/summary", headers=headers)
            assert r2.status_code == 200
            assert upsert_calls == 0
            assert list_node_calls == 1
    finally:
        middleware.token_manager.store = prev
