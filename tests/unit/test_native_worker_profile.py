import importlib.util
from pathlib import Path
from types import SimpleNamespace
import yaml
import pytest
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("native_profile",ROOT/"deployment/oracle/install-native-worker-profile.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def test_merge_idempotent():
    guide=(ROOT/"integrations/hermes/worker-routing.md").read_text()
    text=m.merge_soul("Original\nOther\n",guide)
    assert "Other" in text and text==m.merge_soul(text,guide)
    legacy="Owner\n<!-- coneale-worker-routing-v2 -->\nold routing\n<!-- /coneale-worker-routing-v2 -->\nTail"
    migrated=m.merge_soul(legacy,guide)
    assert "coneale-worker-routing-v3" in migrated
    assert "old routing" not in migrated
    assert migrated==m.merge_soul(migrated,guide)

def test_runtime_profile_verifier_uses_installed_hermes_yaml_parser():
    # The production Hermes venv has ruamel.yaml, but intentionally lacks
    # PyYAML. A PyYAML import here used to skip/rollback the native profile.
    assert "from ruamel.yaml import YAML" in m.RUNTIME_PROFILE_CHECK
    assert "YAML(typ='safe').load" in m.RUNTIME_PROFILE_CHECK
    assert "import yaml" not in m.RUNTIME_PROFILE_CHECK
    compile(m.RUNTIME_PROFILE_CHECK,"<native-profile-check>","exec")

def test_native_failure_diagnostic_is_stage_specific_and_never_echoes_child_output(monkeypatch,capsys):
    monkeypatch.setattr(m.subprocess,"run",lambda *a,**k:SimpleNamespace(
        returncode=1,stdout="private output",stderr="ModuleNotFoundError: No module named 'ruamel.yaml'\n"))
    with pytest.raises(RuntimeError,match="runtime-profile-check"):
        m.run(["python"],stage="runtime-profile-check")
    output=capsys.readouterr().err
    assert "CONEALE_NATIVE_FAILURE stage=runtime-profile-check category=missing_module_ruamel_yaml status=1" in output
    assert "private output" not in output and "No module named" not in output

def test_mcp_discovery_retries_transient_exit_with_a_fixed_bound(monkeypatch,capsys):
    results=iter((SimpleNamespace(returncode=1,stdout="",stderr="transient link failure"),
                  SimpleNamespace(returncode=0,stdout="tools ok",stderr="")))
    sleeps=[]
    monkeypatch.setattr(m.subprocess,"run",lambda *a,**k:next(results))
    monkeypatch.setattr(m.time,"sleep",sleeps.append)
    assert m.run(["hermes","mcp","test"],stage="mcp-discovery",retries=3,retry_delay=2)=="tools ok"
    assert sleeps==[2]
    assert "CONEALE_NATIVE_RETRY stage=mcp-discovery attempt=1/3 category=command_exit" in capsys.readouterr().err

def test_native_retry_policy_rejects_unbounded_or_non_integer_limits():
    with pytest.raises(ValueError):m.run(["hermes"],retries=100)
    with pytest.raises(ValueError):m.run(["hermes"],retries=0)

def test_gateway_health_check_retries_until_active(monkeypatch,capsys):
    states=iter((SimpleNamespace(returncode=3,stdout="inactive",stderr=""),
                 SimpleNamespace(returncode=0,stdout="active\n",stderr="")))
    sleeps=[]
    monkeypatch.setattr(m.subprocess,"run",lambda *a,**k:next(states))
    monkeypatch.setattr(m.time,"sleep",sleeps.append)
    m.wait_gateway_active(attempts=3,delay=1)
    assert sleeps==[1]
    assert "CONEALE_NATIVE_RETRY stage=gateway-active-check attempt=1/3 category=not_active" in capsys.readouterr().err

def test_gateway_health_failure_has_safe_stage_marker(monkeypatch,capsys):
    monkeypatch.setattr(m.subprocess,"run",lambda *a,**k:SimpleNamespace(returncode=3,stdout="failed",stderr="private setting"))
    monkeypatch.setattr(m.time,"sleep",lambda _:None)
    with pytest.raises(RuntimeError,match="did not become active"):
        m.wait_gateway_active(attempts=2,delay=0)
    diagnostic=capsys.readouterr().err
    assert "CONEALE_NATIVE_FAILURE stage=gateway-active-check category=service_not_active status=3" in diagnostic
    assert "private setting" not in diagnostic

def test_native_rollback_is_verified_and_reported():
    text=(ROOT/"deployment/oracle/install-native-worker-profile.py").read_text()
    assert "CONEALE_NATIVE_ROLLBACK status=verified" in text
    assert "CONEALE_NATIVE_ROLLBACK status=failed stage=" in text
    assert "Rollback file verification failed" in text
    assert "wait_gateway_active(stage=\"rollback-gateway-health\"" in text

def test_runtime_profile_check_identifies_failed_policy_without_dumping_profile():
    assert "CONEALE_PROFILE_CHECK_FAILURE check=" in m.RUNTIME_PROFILE_CHECK
    assert "auto_resume_enabled" in m.RUNTIME_PROFILE_CHECK
    assert "interim_messages_suppressed" in m.RUNTIME_PROFILE_CHECK

def test_constrained_release_defers_profile_and_manual_install_preserves_stopped_gateway():
    installer=(ROOT/"deployment/oracle/update-owner-controls.sh").read_text()
    assert 'if [[ -n "$approved_task_id" ]]; then\n  echo "CONEALE_NATIVE_PROFILE status=owner_install_required"\nelse' in installer
    install=installer.index('install-native-worker-profile.py" --apply')
    active_branch=installer.index('if [[ "$native_gateway_was_active" == 1 ]]; then',install)
    assert install < active_branch
    assert "pre-existing stopped gateway was not started" in installer[active_branch:]
    assert 'stage="mcp-discovery"' in (ROOT/"deployment/oracle/install-native-worker-profile.py").read_text()

def test_plan(tmp_path):
    p=tmp_path
    (p/"config.yaml").write_text(yaml.safe_dump({"mcp_servers":{"personal_ai":{"headers":{"Authorization":"fixture"}}},"model":{"default":"unchanged"}}))
    (p/"SOUL.md").write_text("Owner policy\n")
    files,c=m.plan(p)
    assert c["model"]["default"]=="unchanged"
    assert c["mcp_servers"]["personal_ai"]["headers"]["Authorization"]=="fixture"
    assert "personal_ai" in c["platform_toolsets"]["telegram"]
    assert "delegation" in c["platform_toolsets"]["telegram"]
    assert c["delegation"]["auto_resume"] is True
    assert c["delegation"]["max_iterations"] == 40
    assert c["delegation"]["max_concurrent_children"] == 2
    assert "wait_seconds=30" in (ROOT/"integrations/hermes/worker-routing.md").read_text()
    assert {"browser","terminal","browser_vault"}<=set(c["agent"]["disabled_toolsets"])
    assert len(files)==7 and all("scripts" not in str(f) for f in files)
    (p/"skills").symlink_to(p/"elsewhere")
    with pytest.raises(RuntimeError):m.plan(p)
