from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_owner_controls_firewall_is_limited_to_gcp_issuer_upstream():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    assert 'source address="100.86.220.83/32"' in installer
    assert 'port="18083"' in installer
    assert 'port="18084"' not in installer
    assert "firewall-before.txt" in installer


def test_oauth_proxy_routes_are_included_and_introspection_stays_private():
    nginx = (ROOT / "deployment/gcp/device_access/nginx.conf").read_text()
    locations = (ROOT / "deployment/gcp/hermes_auth/nginx-oauth.locations.conf").read_text()
    assert nginx.count("include /etc/device-access/hermes-auth.locations.conf;") == 1
    assert "proxy_pass http://100.124.153.66:18083;" in locations
    assert "location = /pi/token/introspection { return 404; }" in locations


def test_owner_controls_release_copies_oauth_introspection_source_and_backs_it_up():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    source = ROOT / "personal-ai-api/auth/oauth_introspection.py"
    assert source.is_file()
    assert "personal-ai-api/auth/oauth_introspection.py" in installer.split("api_files=(", 1)[1].split("\n)", 1)[0]
    assert "personal-ai-api/routes/auth.py" in installer.split("api_files=(", 1)[1].split("\n)", 1)[0]
    assert "pg-adapter.js" in installer.split("auth_files=(", 1)[1].split(")", 1)[0]
    assert 'for f in "${api_files[@]}"; do paths+=("$api/$f"); done' in installer
    assert "timeout=5.0" in source.read_text()


def test_owner_controls_backs_up_and_removes_only_wrong_issuer_beeper_credential():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    helper = (ROOT / "deployment/clients/beeper_credential.py").read_text()
    assert 'paths+=("$maintenanceenv" "$mcpenv"' in installer
    assert "remove_mismatched_oracle_cache" in installer
    assert "/home/opc/.hermes-pi/mcp-tokens/beeper.json" in installer
    assert "127.0.0.1" in helper and "23374" in helper
    assert "remove_matching_env_value" in helper
    assert "Beeper Server" not in helper


def test_owner_controls_release_retries_same_bot_relay_and_reports_sanitized_diagnostics():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    auth_sources = (ROOT / "deployment/gcp/hermes_auth/src/server.js").read_text()
    retry = (ROOT / "deployment/gcp/hermes_auth/src/same-bot-startup.js").read_text()
    assert "same-bot-startup.js" in installer.split("auth_files=(", 1)[1].split(")", 1)[0]
    assert "initializeSameBotRelay" in auth_sources
    assert "BACKOFF_MS = [500, 1500, 4000]" in retry
    assert "owner-controls-v8" in installer and "owner-controls-v8" in auth_sources
    assert "CONEALE_DEPLOYMENT_FAILURE phase=%s line=%s status=%s" in installer
    assert 'echo "$BASH_COMMAND"' not in installer


def test_approval_bridge_reuses_protected_existing_telegram_configuration():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    assert "/home/opc/.hermes-pi/.env" in installer
    assert "TELEGRAM_BOT_TOKEN" in installer
    assert "p.lstat()" in installer
    assert "stat.S_ISREG(st.st_mode)" in installer
    assert "st.st_uid!=1000" in installer
    assert "stat.S_IMODE(st.st_mode)&0o077" in installer
    assert "getChat" in installer
    assert "getUpdates" not in installer


def test_owner_controls_installer_copies_runtime_config_imported_by_mcp():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    mcp = (ROOT / "pai_mcp/server.py").read_text()
    assert "from control_plane.config import api_base_url" in mcp
    assert "control-plane/config.py" in installer


def test_production_maintenance_executor_is_fixed_and_installed_with_rollback_support():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    executor = (ROOT / "deployment/oracle/maintenance-executor.py").read_text()
    unit = (ROOT / "deployment/oracle/coneale-maintenance-executor.service").read_text()
    assert "--approved-task-id" in installer
    assert "CONEALE_APPROVED_ARCHIVE_SHA256" in installer
    assert "payload_json" in installer and "status" in installer
    assert "/usr/local/libexec/coneale-maintenance-executor.py" in installer
    assert "systemctl daemon-reload" in installer
    assert "deployment/oracle/update-owner-controls.sh" in executor
    assert "git" in executor and "merge-base" in executor
    assert "requires_approval" in executor and "deploy:execute" in executor
    assert "ProtectSystem=full" in unit and "NoNewPrivileges=yes" in unit
    assert "ProtectHome=read-only" in unit
    assert "ReadWritePaths=" in unit and "/home/opc/.hermes-pi" in unit
    assert "BindReadOnlyPaths=/home/opc/.ssh/pai-pi-execution-ed25519 /home/opc/.ssh/known_hosts" in unit
    assert "UNIT_PATH = pathlib.Path(\"/etc/systemd/system/coneale-maintenance-executor.service\")" in executor
    assert '"systemctl", "--no-block", "restart", "coneale-maintenance-executor.service"' in executor
    assert "StateDirectory=coneale-maintenance" in unit
    assert "/home/opc/.ssh/id_ed25519_beeper_admin" in unit
    assert 'executor_substate" == running' in installer
    assert "owner_action_required" not in executor


def test_beeper_executor_is_a_fixed_release_bound_maintenance_action():
    from control_plane.owner_maintenance import BEEPER_EXECUTOR_ACTION, validate_request
    import runpy
    payload={"action":BEEPER_EXECUTOR_ACTION,"release":"a"*40}
    assert validate_request("oracle",payload)==payload
    for invalid in (
        {**payload,"command":"id"}, {"action":BEEPER_EXECUTOR_ACTION,"release":"main"},
        {"action":BEEPER_EXECUTOR_ACTION,"release":"A"*40},
    ):
        with __import__("pytest").raises(ValueError): validate_request("oracle",invalid)
    executor=(ROOT/"deployment/oracle/maintenance-executor.py").read_text()
    assert '"deployment/oracle/update-beeper-cli-executor.sh"' in executor
    assert "ALLOWED_DEPLOY_SCRIPTS[payload[\"action\"]]" in executor
    assert "BEEPER_EXECUTOR_ACTION" in executor
    assert "'probe':'get_accounts'" in (ROOT/"deployment/oracle/update-beeper-cli-executor.sh").read_text()
    assert "CONEALE_BEEPER_EXECUTOR_FAILURE" in executor
    import re
    script=(ROOT/"deployment/oracle/update-beeper-cli-executor.sh").read_text()
    remote=re.search(r"remote_program=\$\(cat <<'PY'\n(.*?)\nPY\n\)\n",script,re.S)
    assert remote, "remote installer must remain a separately syntax-checked fixed program"
    compile(remote.group(1), "remote-beeper-installer", "exec")
    assert "StrictHostKeyChecking=yes" in script and "10.0.1.152" in script
    assert "SHA256:8AFqnqPdY7GU1Px4lTUV9SLRcpLmfFJu0a7L3aOBVag" in script
    parsed=runpy.run_path(str(ROOT/"deployment/oracle/maintenance-executor.py"))["deployment_failure"]
    message,details=parsed("token=never-log\nCONEALE_BEEPER_EXECUTOR_FAILURE phase=postinstall_probe status=1 rollback=verified\n")
    assert message=="Beeper CLI executor deployment failed during postinstall_probe (status 1); rollback verified"
    assert details["beeper_rollback_status"]=="verified" and "never-log" not in message
    _,not_needed=parsed("CONEALE_BEEPER_EXECUTOR_FAILURE phase=private_ssh status=1 rollback=not_needed\n")
    assert not_needed["beeper_rollback_status"]=="not_needed"


def test_executor_refresh_waits_until_the_deployment_task_outcome_is_persisted():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    executor = (ROOT / "deployment/oracle/maintenance-executor.py").read_text()
    assert "schedule_executor_refresh" not in installer
    assert "coneale-maintenance-refresh-" not in installer
    assert 'get_store().finish_task(task_id, outcome)' in executor
    assert executor.index("execute(task)") < executor.index("current_unit_mtime = UNIT_PATH.stat().st_mtime_ns")
    assert '"systemctl", "--no-block", "restart", "coneale-maintenance-executor.service"' in executor
    assert installer.rstrip().endswith('trap - ERR INT TERM')


def test_maintenance_failure_diagnostics_accept_only_fixed_sanitized_record():
    import runpy

    module = runpy.run_path(str(ROOT / "deployment/oracle/maintenance-executor.py"))
    parse = module["deployment_failure"]
    message, fields = parse(
        "private token should not be included\n"
        "CONEALE_DEPLOYMENT_FAILURE phase=telegram-polling line=513 status=1\n"
    )
    assert message == "Deployment failed in phase telegram-polling at installer line 513 (status 1)"
    assert fields == {"deployment_phase": "telegram-polling", "installer_line": "513", "installer_status": "1"}
    fallback, empty = parse("bot token=secret\nInstaller error with credentials")
    assert fallback == "Constrained installer exited with a nonzero status"
    assert empty == {}
    assert "secret" not in fallback

def test_native_profile_failure_diagnostic_is_retained_without_child_output():
    import runpy

    parse = runpy.run_path(str(ROOT / "deployment/oracle/maintenance-executor.py"))["deployment_failure"]
    message, fields = parse(
        "private child output containing token=never-store\n"
        "CONEALE_NATIVE_FAILURE stage=runtime-profile-check category=missing_module_ruamel_yaml status=1\n"
        "CONEALE_DEPLOYMENT_FAILURE phase=native-async-continuation line=585 status=1\n"
    )
    assert message == (
        "Deployment failed in phase native-async-continuation at installer line 585 (status 1); "
        "native step runtime-profile-check failed (missing_module_ruamel_yaml, status 1)"
    )
    assert fields == {
        "deployment_phase": "native-async-continuation",
        "installer_line": "585",
        "installer_status": "1",
        "native_failure_stage": "runtime-profile-check",
        "native_failure_category": "missing_module_ruamel_yaml",
        "native_failure_status": "1",
    }
    assert "never-store" not in message

def test_native_profile_rollback_status_is_audited_without_child_output():
    import runpy
    parse=runpy.run_path(str(ROOT/"deployment/oracle/maintenance-executor.py"))["deployment_failure"]
    message,fields=parse(
        "private output token=x\n"
        "CONEALE_NATIVE_FAILURE stage=gateway-active-check category=service_not_active status=3\n"
        "CONEALE_NATIVE_ROLLBACK status=verified\n"
        "CONEALE_DEPLOYMENT_FAILURE phase=native-async-continuation line=585 status=1\n"
    )
    assert "native profile rollback verified" in message
    assert fields["native_rollback_status"]=="verified"
    assert "token=x" not in message


def test_executor_passes_the_actual_hashed_archive_to_installer(tmp_path, monkeypatch):
    import hashlib
    import runpy
    import subprocess

    source = tmp_path / "fixture"
    source.mkdir()
    installer = source / "deployment/oracle/update-owner-controls.sh"
    installer.parent.mkdir(parents=True)
    installer.write_text("#!/bin/bash\nexit 0\n")
    beeper_installer = source / "deployment/oracle/update-beeper-cli-executor.sh"
    beeper_installer.write_text("#!/bin/bash\nexit 0\n")
    native_installer = source / "deployment/oracle/install-native-worker-profile.py"
    native_installer.write_text("raise SystemExit(0)\n")

    def git(*args):
        return subprocess.check_output(("git", "-C", str(source), *args), text=True).strip()

    git("init", "-q", "-b", "main")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "reviewed fixture")
    sha = git("rev-parse", "HEAD")

    module = runpy.run_path(str(ROOT / "deployment/oracle/maintenance-executor.py"))
    execute = module["execute"]
    env = execute.__globals__
    monkeypatch.setitem(env, "REPO", source.as_uri())
    monkeypatch.setitem(env, "STAGE_ROOT", tmp_path / "staging")
    monkeypatch.setitem(env, "require_protected_staging", lambda path: path.mkdir(mode=0o700))
    monkeypatch.setitem(env, "audit", lambda *args: None)

    class Store:
        @staticmethod
        def finish_task(task_id, result, *, error=None):
            assert error is None
            assert result["returncode"] == 0
            return True

    monkeypatch.setitem(env, "get_store", Store)
    real_run = subprocess.run

    def run(args, **kwargs):
        if args[0] == "bash":
            settings = kwargs["env"]
            checkout = Path(args[2])
            archive = Path(settings["CONEALE_APPROVED_ARCHIVE_PATH"])
            assert archive == checkout.parent / "release.tar"
            assert hashlib.sha256(archive.read_bytes()).hexdigest() == settings["CONEALE_APPROVED_ARCHIVE_SHA256"]
            assert (checkout / "RELEASE").read_text().strip() == sha
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "curl":
            return subprocess.CompletedProcess(args, 0, '{"status":"ok"}', "")
        return real_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    execute({
        "task_id": "task_" + "1" * 24,
        "target_node": "oracle",
        "operation": "owner_maintenance",
        "status": "running",
        "approved": True,
        "requires_approval": True,
        "required_scope": "deploy:execute",
        "claimed_at": "now",
        "payload": {"action": "deploy_hermes_control_plane", "release": sha},
    })

def test_video_skill_catalog_and_files_are_deployed_together():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    for name in ("SKILL.md", "UPSTREAM.json", "reference/repositories.md", "reference/repositories.json"):
        relative = "pai_mcp/shared_skills/video-production/" + name
        assert relative in installer
        assert (ROOT / relative).is_file()
    assert 'install -d -o root -g root -m 0755 "$(dirname "$api/$f")"' in installer
    assert 'for f in "${api_files[@]}"; do paths+=("$api/$f"); done' in installer

def test_study_guidance_is_in_approved_installer():
    installer=(ROOT/"deployment/oracle/update-owner-controls.sh").read_text()
    for name in ("SKILL.md","UPSTREAM.json","reference/notes-prompt.md","reference/workflow.md"):
        path="pai_mcp/shared_skills/study-notes/"+name
        assert path in installer and (ROOT/path).is_file()
    assert 'install -d -o root -g root -m 0755 "$(dirname "$api/$f")"' in installer

def test_approved_release_contains_scoped_oracle_beeper_cli_adapter_and_skill():
    installer=(ROOT/"deployment/oracle/update-owner-controls.sh").read_text()
    block=installer.split("api_files=(",1)[1].split("\n)",1)[0]
    for path in (
        "integrations/__init__.py",
        "integrations/beeper/__init__.py",
        "integrations/beeper/cli_executor.py",
        "pai_mcp/shared_skills/beeper-cli/SKILL.md",
        "pai_mcp/shared_skills/beeper-cli/UPSTREAM.json",
    ):
        assert path in block
        assert (ROOT/path).is_file()
    assert 'for f in "${api_files[@]}"; do paths+=("$api/$f"); done' in installer

def test_reviewed_shared_skill_catalog_is_fully_deployed():
    installer=(ROOT/"deployment/oracle/update-owner-controls.sh").read_text()
    block=installer.split("api_files=(",1)[1].split("\n)",1)[0]
    skills=(ROOT/"pai_mcp/shared_skills")
    expected=[]
    for name in (
        "claude-design", "coneale-branch-finish", "coneale-project-audit",
        "dogfood", "humanizer", "popular-web-designs", "systematic-debugging",
    ):
        expected.extend(p.relative_to(ROOT).as_posix() for p in sorted((skills/name).rglob("*")) if p.is_file())
    for relative in expected:
        assert relative in block, f"reviewed skill file omitted from production allowlist: {relative}"
    assert 'install -d -o root -g root -m 0755 "$(dirname "$api/$f")"' in installer

def test_authoritative_oracle_soul_is_synchronized_and_deployed_atomically():
    root=ROOT
    installer=(root/"deployment/oracle/update-owner-controls.sh").read_text()
    core=(root/"deployment/oracle/install-core.sh").read_text()
    unit=(root/"deployment/systemd/personal-ai-mcp.service").read_text()
    helper=(root/"deployment/oracle/sync-owner-soul.py").read_text()
    assert "deployment/oracle/sync-owner-soul.py" in installer
    assert "deployment/oracle/coneale-owner-soul-sync.service" in installer
    assert "deployment/oracle/coneale-owner-soul-sync.path" in installer
    assert "deployment/systemd/personal-ai-mcp.service" in installer
    assert "coneale-owner-soul-sync.service" in core
    assert "enable --now coneale-owner-soul-sync.path" in core
    assert "Requires=personal-ai-api.service coneale-owner-soul-sync.service" in unit
    assert "ProtectHome=true" in unit
    assert "SOURCE = pathlib.Path(\"/home/opc/.hermes-pi/SOUL.md\")" in helper
    assert "DESTINATION = pathlib.Path(\"/var/lib/pai-mcp/owner/SOUL.md\")" in helper
    assert "os.replace(temp_name, DESTINATION)" in helper
    assert "st_nlink != 1" in helper and "MAX_BYTES = 16_384" in helper

def test_custom_registry_release_preserves_distinct_credentials_and_readiness():
    installer=(ROOT/"deployment/oracle/update-owner-controls.sh").read_text()
    for path in ("mcp-registry-key","mcp-registry-broker-token","mcp-upstream.js","mcp-registry.js","pai_mcp/integrations.py"):
        assert path in installer
    assert "mcp_registry_ready" in installer
    assert "Registry encryption key missing" in installer
    assert "secrets.token_hex(32)" in installer


def test_owner_controls_manifest_includes_cloud_browser_app_and_mcp_oauth():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    api_block = installer.split("api_files=(", 1)[1].split("\n)", 1)[0]
    auth_block = installer.split("auth_files=(", 1)[1].split(")", 1)[0]
    for path in (
        "control-plane/cloud/__init__.py",
        "control-plane/cloud/registry.py",
        "personal-ai-api/server/app.py",
        "personal-ai-api/routes/cloud.py",
        "personal-ai-api/routes/browser.py",
    ):
        assert path in api_block, f"missing from api_files: {path}"
        assert (ROOT / path).is_file()
    assert "mcp-oauth.js" in auth_block
    assert (ROOT / "deployment/gcp/hermes_auth/src/mcp-oauth.js").is_file()
    assert "PAI_CONSOLE_TOKEN_FILE" in installer
    assert "console-api-token" in installer
    assert 'set(data.get("scopes",[]))!={"tasks:approve"}' in installer


def test_owner_controls_avoids_runuser_for_pai_api_and_provisions_central_cloud_dir():
    installer = (ROOT / "deployment/oracle/update-owner-controls.sh").read_text()
    assert "runuser -u pai-api" not in installer
    assert "run_db_cli()" in installer
    assert "setpriv --reuid=" in installer
    assert 'systemctl stop personal-ai-api.service' in installer
    assert "install -d -o root -g pai-api -m 0750 /etc/personal-ai/cloud" in installer


def test_admin_console_exposes_all_ten_sections_and_diagnostics():
    server_js = (ROOT / "deployment/gcp/hermes_auth/src/server.js").read_text()
    for route in (
        "'/auth/overview'",
        "'/auth/nodes'",
        "'/auth/cloud'",
        "'/auth/tasks'",
        "'/auth/workflows'",
        "'/auth/skills'",
        "'/auth/gateway'",
        "'/auth/settings'",
        "'/auth/browser'",
        "'/auth/sessions'",
    ):
        assert route in server_js
    assert "/v1/nodes/placement-preview" in server_js
    assert "/v1/workflows/schedules" in server_js
    assert "/beeper/health" in server_js
    assert "/v1/diagnostics" in server_js
    assert "/v1/audit" in server_js
