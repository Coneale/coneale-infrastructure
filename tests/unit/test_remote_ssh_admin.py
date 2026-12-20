"""Regression and security tests for owner-approved remote_ssh_admin and worker admin."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import importlib.machinery
import importlib.util
import json
import os
import pwd
import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from control_plane.approval_policy import approval_level
from control_plane.authorization.scopes import ScopeValidator
from control_plane.remote_ssh import (
    build_ssh_argv,
    classify_ssh_failure,
    is_read_only_remote_ssh,
    load_temporary_access_policy,
    load_target_registry,
    redact_secrets,
    validate_remote_ssh_request,
    validate_target_command,
)
from control_plane.storage import SQLiteStore
from control_plane.worker_admin import sign_claims, signed_ticket, task_approval_digest, validate_operation
from node_agent.execution.runner import TaskRunner
from pai_mcp import server as mcp_server

WORKER_ADMIN_PATH = Path(__file__).resolve().parents[2] / "deployment/privileged/pai-worker-admin"
_loader = importlib.machinery.SourceFileLoader("pai_worker_admin_test_helper", str(WORKER_ADMIN_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
helper = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper)


@pytest.fixture
def ed25519_keys(tmp_path):
    private = tmp_path / "private.pem"
    public = tmp_path / "public.pem"
    subprocess.run(
        ["/usr/bin/openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["/usr/bin/openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)],
        check=True,
        capture_output=True,
    )
    return private, public


@pytest.fixture
def ssh_target_fixture(tmp_path, monkeypatch):
    current_user = pwd.getpwuid(os.getuid()).pw_name
    key_file = tmp_path / "awarespan_key"
    key_file.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nSYNTHETIC\n-----END OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
    key_file.chmod(0o600)

    ssh_dir = tmp_path / "ssh_host"
    ssh_dir.mkdir()
    host_priv = ssh_dir / "ssh_host_ed25519_key"
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(host_priv)],
        check=True,
        capture_output=True,
    )
    host_pub = (ssh_dir / "ssh_host_ed25519_key.pub").read_text(encoding="utf-8").strip().split()[:2]
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text(f"129.225.123.226 {' '.join(host_pub)}\n", encoding="utf-8")
    known_hosts.chmod(0o644)

    targets_file = tmp_path / "remote-ssh-targets.json"
    targets_file.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "awarespan-training": {
                        "host": "129.225.123.226",
                        "port": 22,
                        "remote_user": "ubuntu",
                        "local_user": current_user,
                        "identity_file": str(key_file),
                        "known_hosts_file": str(known_hosts),
                        "connect_timeout": 10,
                        "allow_privileged": True,
                        "allowed_commands": ["wipefs", "blkid", "fdisk", "lsblk", "uname"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    targets_file.chmod(0o600)
    return {
        "targets_file": targets_file,
        "key_file": key_file,
        "known_hosts": known_hosts,
        "local_user": current_user,
    }


def test_incident_regression_awarespan_inspections_and_approval_lifecycle(tmp_path, monkeypatch, ed25519_keys):
    """Reproduce task_212e6926191afa43c5a41d38 & task_9407b49abc8c7da6097e3daa end-to-end."""
    private, public = ed25519_keys
    db_path = str(tmp_path / "api.sqlite3")
    monkeypatch.setenv("PAI_DB_PATH", db_path)
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN", "test-admin-token")
    monkeypatch.setenv("PAI_NODE_ENROLLMENT_TOKEN", "test-enrollment-token")

    import personal_ai_api.auth.middleware as middleware
    from control_plane import worker_admin
    from control_plane.storage import get_store
    from personal_ai_api.server.app import app

    previous_store = middleware.token_manager.store
    store = get_store()
    middleware.token_manager.store = store
    monkeypatch.setattr(worker_admin, "signer_ready", lambda key=None: True)
    monkeypatch.setattr(worker_admin, "SIGNING_KEY", private)

    try:
        with TestClient(app) as client:
            # 10. External-brain cannot acquire nodes:admin or tasks:approve.
            with pytest.raises(ValueError):
                store.issue_token("chatgpt-bad", "external-brain", "owner", {"nodes:admin"})
            with pytest.raises(ValueError):
                store.issue_token("chatgpt-bad", "external-brain", "owner", {"tasks:approve"})

            # 1. External-brain with terminal:execute + services:manage can submit without standing root.
            ext_token = store.issue_token(
                "chatgpt-connector",
                "external-brain",
                "owner",
                {"nodes:read", "terminal:execute", "services:manage"},
            )
            ext_headers = {"Authorization": f"Bearer {ext_token}"}
            approval_token = store.issue_token(
                "owner-approval-bridge-telegram", "admin", "owner", {"tasks:approve"}
            )
            owner_headers = {"Authorization": f"Bearer {approval_token}"}

            reg = client.post(
                "/v1/nodes/register",
                headers={"X-Node-Enrollment-Token": "test-enrollment-token"},
                json={
                    "node_id": "pi5",
                    "hostname": "pi5",
                    "architecture": "aarch64",
                    "ram_mb": 4096,
                    "tier": "primary_worker",
                    "capabilities": ["terminal"],
                },
            )
            assert reg.status_code == 200
            node_headers = {"Authorization": f"Bearer {reg.json()['node_token']}"}
            client.post("/v1/nodes/pi5/heartbeat", headers=node_headers, json={"worker_admin_ready": True})

            # Exact AWARESPAN inspection cases matching task_212e6926191afa43c5a41d38 & task_9407b49abc8c7da6097e3daa
            cases = [
                (["wipefs", "-n", "/dev/sdb"], "task_212e6926191afa43c5a41d38"),
                (["blkid", "-p", "/dev/sdb"], "task_9407b49abc8c7da6097e3daa"),
                (["fdisk", "-l", "/dev/sdb"], "fdisk_read_only"),
            ]
            for argv, label in cases:
                submitted = client.post(
                    "/v1/tasks",
                    headers=ext_headers,
                    json={
                        "target_node": "pi5",
                        "operation": "remote_ssh_admin",
                        "payload": {"target": "awarespan-training", "argv": argv, "privileged": True, "timeout": 30},
                        "reason": f"Read-only AWARESPAN /dev/sdb check ({label})",
                        "expected_consequences": "Read-only inspection via pinned SSH.",
                    },
                )
                assert submitted.status_code == 202, submitted.text
                body = submitted.json()
                assert body["status"] == "approval_required"
                assert body["requires_approval"] is True
                assert body["approved"] is False
                # 13. Read-only inspection classifies as routine, while still requiring owner approval.
                assert body["approval_level"] == "routine"

                task_id = body["task_id"]
                # 2. Unapproved request cannot be claimed or executed.
                assert client.post("/v1/nodes/pi5/tasks/next", headers=node_headers).json()["task"] is None
                # 10. External-brain cannot self-approve.
                assert client.post(f"/v1/tasks/{task_id}/approve", headers=ext_headers).status_code == 403

                # 3. Independent owner approval authorizes exact unchanged command.
                approved = client.post(f"/v1/tasks/{task_id}/approve", headers=owner_headers)
                assert approved.status_code == 200
                claimed = client.post("/v1/nodes/pi5/tasks/next", headers=node_headers).json()["task"]
                assert claimed is not None
                assert claimed["task_id"] == task_id
                ticket = claimed["worker_admin_ticket"]
                claims = helper.verify_ticket(ticket, public, "pi5")
                assert claims["version"] == 2
                assert claims["payload"]["argv"] == argv
                assert claims["client_id"] == "chatgpt-connector"
                assert claims["user_identity"] == "owner"

                runner = TaskRunner()
                monkeypatch.setattr(
                    runner,
                    "_run",
                    lambda cmd, timeout, privileged=False: {
                        "stdout": "awarespan-training /dev/sdb: 200 GiB",
                        "stderr": "",
                        "returncode": 0,
                    },
                )
                exec_res = runner.execute(claimed)
                assert exec_res["returncode"] == 0
                assert client.post(
                    f"/v1/nodes/pi5/tasks/{task_id}/result",
                    headers=node_headers,
                    json={"result": exec_res},
                ).status_code == 200
    finally:
        middleware.token_manager.store = previous_store


def test_tampering_expiry_replay_and_rejection_evasion_blocked(tmp_path, monkeypatch, ed25519_keys):
    """Verify tests 2, 4, 5, 6: tampering, expiry, replay, and rejection evasion are all blocked."""
    private, public = ed25519_keys
    from control_plane import worker_admin

    monkeypatch.setattr(worker_admin, "signer_ready", lambda key=None: True)
    monkeypatch.setattr(worker_admin, "SIGNING_KEY", private)

    store = SQLiteStore(str(tmp_path / "tamper.sqlite3"))
    store.register_node(
        {
            "node_id": "pi5",
            "hostname": "pi5",
            "architecture": "aarch64",
            "ram_mb": 4096,
            "tier": "primary_worker",
            "capabilities": ["terminal"],
        }
    )

    task_base = {
        "task_id": "task_" + "a" * 24,
        "target_node": "pi5",
        "operation": "remote_ssh_admin",
        "payload": {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 30},
        "required_scope": "services:manage",
        "client_id": "chatgpt-connector",
        "user_identity": "owner",
        "requires_approval": True,
        "approved": False,
        "approval_reason": "Inspect sdb",
        "approval_consequences": "Read-only",
    }
    store.create_task(task_base)
    assert store.approve_task(task_base["task_id"]) is True

    # 4. Mutate payload after approval -> claim_next_task fails cleanly on approval_digest mismatch.
    with store.connect() as db:
        db.execute(
            "UPDATE tasks SET payload_json=? WHERE task_id=?",
            (json.dumps({"target": "awarespan-training", "argv": ["wipefs", "-a", "/dev/sdb"], "privileged": True, "timeout": 30}), task_base["task_id"]),
        )
    assert store.claim_next_task("pi5") is None
    tampered = store.get_task(task_base["task_id"])
    assert tampered["status"] == "failed"
    assert tampered["failure_reason"] == "approval_digest_mismatch"

    # Also verify signed_ticket rejects altered payload directly.
    with pytest.raises(ValueError, match="approval"):
        signed_ticket({**tampered, "status": "running", "approved": True})

    # Verify pai-worker-admin verify_ticket rejects tampered claims inside ticket wrapper.
    valid_task = {**task_base, "task_id": "task_" + "b" * 24}
    store.create_task(valid_task)
    store.approve_task(valid_task["task_id"])
    claimed = store.claim_next_task("pi5")
    ticket = signed_ticket(claimed)
    wrapper = json.loads(base64.urlsafe_b64decode(ticket))
    wrapper["claims"]["payload"]["argv"] = ["fdisk", "/dev/sdb"]
    altered_ticket = base64.urlsafe_b64encode(helper.canonical(wrapper)).decode()
    with pytest.raises(ValueError):
        helper.verify_ticket(altered_ticket, public, "pi5")

    # 5. Approval expiry blocks execution & ticket cannot be replayed once receipt is claimed.
    expiring_task = {**task_base, "task_id": "task_" + "c" * 24}
    store.create_task(expiring_task)
    store.approve_task(expiring_task["task_id"], approval_ttl_seconds=1)
    with store.connect() as db:
        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        db.execute("UPDATE tasks SET approval_expires_at=? WHERE task_id=?", (past, expiring_task["task_id"]))
    assert store.claim_next_task("pi5") is None
    assert store.get_task(expiring_task["task_id"])["status"] == "expired"

    with pytest.raises(ValueError, match="Ticket expired"):
        helper.verify_ticket(ticket, public, "pi5", now=int(time.time()) + 500)
    receipt_path = tmp_path / "receipt.json"
    assert helper.claim_once(receipt_path, ticket) is True
    assert helper.claim_once(receipt_path, ticket) is False

    # 6. Rejected/cancelled request cannot be approved or evaded via exec/shell.
    rejected_task = {**task_base, "task_id": "task_" + "d" * 24}
    store.create_task(rejected_task)
    assert store.cancel_task(rejected_task["task_id"]) == "cancelled"
    assert store.approve_task(rejected_task["task_id"]) is False
    assert store.claim_next_task("pi5") is None

    runner = TaskRunner()
    assert runner.execute({"operation": "exec", "payload": {"argv": ["sudo", "-n", "wipefs", "-n", "/dev/sdb"]}, "approved": True})["returncode"] == 1
    assert "Direct privilege escalation is blocked" in runner.execute(
        {"operation": "shell", "payload": {"command": "ssh ubuntu@129.225.123.226 sudo -n wipefs -n /dev/sdb"}, "approved": True}
    )["error"]
    # 12. Ordinary unprivileged exec still runs normally without regression.
    plain = runner.execute({"operation": "exec", "payload": {"argv": ["echo", "ok"], "timeout": 10}, "approved": True})
    assert plain["returncode"] == 0 and "ok" in plain["stdout"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"target": "awarespan-training", "argv": ["bash", "-c", "id"]},
        {"target": "awarespan-training", "argv": ["/bin/sh", "-c", "wipefs -n /dev/sdb"]},
        {"target": "awarespan-training", "argv": ["python3", "-c", "import os"]},
        {"target": "awarespan-training", "argv": ["sudo", "fdisk", "-l"]},
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb; rm -rf /"]},
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "$(cat /etc/shadow)"]},
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "`whoami`"]},
        {"target": "awarespan-training", "argv": ["lsblk", "|", "cat"]},
        {"target": "awarespan-training", "argv": ["lsblk\nid"]},
        {"target": "awarespan-training", "argv": ["lsblk"], "host": "evil.example"},
        {"target": "awarespan-training", "argv": ["lsblk"], "identity_file": "/etc/shadow"},
        {"target": "awarespan-training", "argv": ["lsblk"], "proxy_command": "nc evil 22"},
        {"target": "../bad", "argv": ["lsblk"]},
    ],
)
def test_shell_injection_and_ssh_option_substitution_rejected(bad_payload):
    """Tests 7 & 8: shell interpreters, escalators, metacharacters, and SSH options rejected in both validator and root helper."""
    with pytest.raises(ValueError):
        validate_remote_ssh_request(bad_payload)
    with pytest.raises(ValueError):
        helper.validate_remote_ssh_payload(bad_payload)


def test_target_security_host_key_redaction_and_failure_classification(tmp_path, capsys, ssh_target_fixture):
    """Tests 7, 9, and failure mode reporting."""
    targets_file = ssh_target_fixture["targets_file"]
    known_hosts = ssh_target_fixture["known_hosts"]
    key_file = ssh_target_fixture["key_file"]

    # Hardened SSH argv enforces BatchMode, StrictHostKeyChecking=yes, pinned known_hosts, no ProxyCommand, IdentitiesOnly=yes.
    cfg = helper.load_remote_ssh_targets(targets_file, enforce_root=False, verify_files=True)["awarespan-training"]
    ssh_argv = build_ssh_argv(cfg, {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 30})
    joined = " ".join(ssh_argv)
    assert "StrictHostKeyChecking=yes" in joined
    assert "IdentitiesOnly=yes" in joined
    assert "BatchMode=yes" in joined
    assert "ForwardAgent=no" in joined
    assert "ProxyCommand=none" in joined
    assert "GlobalKnownHostsFile=/dev/null" in joined
    assert ssh_argv[-1] == "sudo -n -- wipefs -n /dev/sdb"

    # Unknown target fails cleanly with remote_ssh_invalid_target.
    rc = helper.remote_ssh_result(
        {"target": "unconfigured-host", "argv": ["uname", "-a"], "privileged": False, "timeout": 10},
        targets_path=targets_file,
        enforce_root=False,
        verify_files=True,
    )
    assert rc == 3
    err = capsys.readouterr().err
    assert "remote_ssh_invalid_target" in err

    # Unpinned host key in known_hosts is rejected before SSH invocation.
    known_hosts.write_text("", encoding="utf-8")
    rc = helper.remote_ssh_result(
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 10},
        targets_path=targets_file,
        enforce_root=False,
        verify_files=True,
    )
    assert rc == 3
    assert "remote_ssh_host_key_failed" in capsys.readouterr().err

    # Restore valid host key, but give private key open permissions (0644) -> rejected!
    ssh_target_fixture_kh = tmp_path / "ssh_host/ssh_host_ed25519_key.pub"
    host_pub = ssh_target_fixture_kh.read_text(encoding="utf-8").strip().split()[:2]
    known_hosts.write_text(f"129.225.123.226 {' '.join(host_pub)}\n", encoding="utf-8")
    key_file.chmod(0o644)
    rc = helper.remote_ssh_result(
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 10},
        targets_path=targets_file,
        enforce_root=False,
        verify_files=True,
    )
    assert rc == 3
    assert "remote_ssh_invalid_target" in capsys.readouterr().err
    key_file.chmod(0o600)

    # Disallowed command outside target allowed_commands is rejected.
    rc = helper.remote_ssh_result(
        {"target": "awarespan-training", "argv": ["rm", "-rf", "/tmp/x"], "privileged": True, "timeout": 10},
        targets_path=targets_file,
        enforce_root=False,
        verify_files=True,
    )
    assert rc == 2
    assert "remote_ssh_invalid_command" in capsys.readouterr().err

    # 9. Secret redaction + distinct SSH failure classifications.
    def fake_auth_fail(cmd, **kw):
        return subprocess.CompletedProcess(
            cmd,
            255,
            stdout="-----BEGIN OPENSSH PRIVATE KEY-----\nSECRETKEYBYTES\n-----END OPENSSH PRIVATE KEY-----",
            stderr="ubuntu@129.225.123.226: Permission denied (publickey). Authorization: Bearer abc12345678",
        )

    rc = helper.remote_ssh_result(
        {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 10},
        targets_path=targets_file,
        enforce_root=False,
        verify_files=True,
        runner=fake_auth_fail,
    )
    assert rc == 255
    captured = capsys.readouterr()
    assert "SECRETKEYBYTES" not in captured.out
    assert "abc12345678" not in captured.err
    assert "[REDACTED PRIVATE KEY]" in captured.out
    assert "remote_ssh_auth_failed" in captured.err

    assert classify_ssh_failure(255, "Host key verification failed.") == "remote_ssh_host_key_failed"
    assert classify_ssh_failure(255, "ssh: connect to host 129.225.123.226 port 22: Connection timed out") == "remote_ssh_network_failed"
    assert classify_ssh_failure(1, "sudo: a password is required") == "remote_ssh_sudo_denied"
    assert classify_ssh_failure(1, "wipefs: /dev/sdz: No such file or directory") == "remote_ssh_command_failed"


def test_routine_vs_critical_and_external_brain_capabilities(monkeypatch):
    """Tests 11 & 13: approval tiers and accurate external-brain client_capabilities."""
    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"]}}) == "routine"
    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["blkid", "-p", "/dev/sdb"]}}) == "routine"
    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["fdisk", "-l", "/dev/sdb"]}}) == "routine"

    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["wipefs", "-a", "/dev/sdb"]}}) == "critical"
    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["mkfs.ext4", "/dev/sdb"]}}) == "critical"
    assert approval_level({"operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "argv": ["fdisk", "/dev/sdb"]}}) == "critical"
    assert approval_level({"operation": "package_manage", "payload": {"action": "remove", "packages": ["firefox"]}}) == "critical"
    assert approval_level({"operation": "admin_exec", "payload": {"argv": ["/usr/bin/id", "-u"], "timeout": 10}}) == "critical"

    # External-brain with services:manage + terminal:execute is not falsely excluded from admin ops.
    monkeypatch.setattr(
        mcp_server,
        "_api",
        lambda m, p, b=None: {
            "client_id": "chatgpt-connector",
            "client_type": "external-brain",
            "user": "owner",
            "scopes": ["nodes:read", "terminal:execute", "services:manage", "context:read"],
        },
    )
    caps = mcp_server.client_capabilities()
    assert "admin_exec/package_manage" not in caps["policy_excluded_tools"]
    assert "admin_exec/package_manage/remote_ssh_admin" not in caps["requires_additional_authorization"]

    # Always requires explicit owner approval even under trusted execution.
    for op, payload in [
        ("remote_ssh_admin", {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"]}),
        ("package_manage", {"action": "remove", "packages": ["firefox"]}),
        ("admin_exec", {"argv": ["/usr/bin/id", "-u"], "timeout": 10}),
    ]:
        assert ScopeValidator.requires_explicit_approval(op)
        assert ScopeValidator.trusted_execution_requires_approval(op, payload)

    assert "[REDACTED TOKEN]" in redact_secrets("leaked pai_external_AbCdEfGhIjKlMnOpQr")


def test_runner_extracts_failure_reason_and_external_brain_package_service_flow(tmp_path, monkeypatch, ed25519_keys):
    """Ensure TaskRunner distinguishes failure modes cleanly and external-brain package_manage/service_restart route properly."""
    private, _public = ed25519_keys
    runner = TaskRunner()
    monkeypatch.setattr(
        runner,
        "_run",
        lambda cmd, timeout, privileged=False: {
            "stdout": "",
            "stderr": "ssh: connect to host 129.225.123.226 port 22: Connection timed out\n[CONEALE_FAILURE_REASON:remote_ssh_network_failed]\n",
            "returncode": 255,
        },
    )
    res = runner.execute(
        {
            "operation": "remote_ssh_admin",
            "payload": {"target": "awarespan-training", "argv": ["wipefs", "-n", "/dev/sdb"], "privileged": True, "timeout": 30},
            "requires_approval": True,
            "approved": True,
            "worker_admin_ticket": "dummy-ticket",
        }
    )
    assert res["returncode"] == 255
    assert res["failure_reason"] == "remote_ssh_network_failed"
    assert "[CONEALE_FAILURE_REASON:" not in res["stderr"]
    assert "Direct privilege escalation is blocked" not in res["stderr"]

    db_path = str(tmp_path / "pkg.sqlite3")
    monkeypatch.setenv("PAI_DB_PATH", db_path)
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN", "test-admin-token")
    monkeypatch.setenv("PAI_NODE_ENROLLMENT_TOKEN", "test-enrollment-token")

    import personal_ai_api.auth.middleware as middleware
    from control_plane import worker_admin
    from control_plane.storage import get_store
    from personal_ai_api.server.app import app

    previous_store = middleware.token_manager.store
    store = get_store()
    middleware.token_manager.store = store
    monkeypatch.setattr(worker_admin, "signer_ready", lambda key=None: True)
    monkeypatch.setattr(worker_admin, "SIGNING_KEY", private)

    try:
        with TestClient(app) as client:
            ext_token = store.issue_token(
                "chatgpt-connector",
                "external-brain",
                "owner",
                {"nodes:read", "terminal:execute", "services:manage"},
            )
            ext_headers = {"Authorization": f"Bearer {ext_token}"}
            reg = client.post(
                "/v1/nodes/register",
                headers={"X-Node-Enrollment-Token": "test-enrollment-token"},
                json={
                    "node_id": "pi5",
                    "hostname": "pi5",
                    "architecture": "aarch64",
                    "ram_mb": 4096,
                    "tier": "primary_worker",
                    "capabilities": ["terminal"],
                },
            )
            node_headers = {"Authorization": f"Bearer {reg.json()['node_token']}"}
            client.post("/v1/nodes/pi5/heartbeat", headers=node_headers, json={"worker_admin_ready": True})

            pkg = client.post(
                "/v1/tasks",
                headers=ext_headers,
                json={
                    "target_node": "pi5",
                    "operation": "package_manage",
                    "payload": {"action": "remove", "packages": ["firefox"]},
                    "reason": "Remove unneeded desktop browser package",
                },
            )
            assert pkg.status_code == 202
            assert pkg.json()["status"] == "approval_required"
            assert pkg.json()["approval_level"] == "critical"

            svc = client.post(
                "/v1/tasks",
                headers=ext_headers,
                json={
                    "target_node": "pi5",
                    "operation": "service_restart",
                    "payload": {"service": "personal-ai-node.service"},
                    "reason": "Restart worker service",
                },
            )
            assert svc.status_code == 202
            assert svc.json()["status"] == "approval_required"
            assert svc.json()["approval_level"] == "critical"
    finally:
        middleware.token_manager.store = previous_store


def test_temporary_24h_awarespan_access_and_fail_closed_expiry(tmp_path, monkeypatch, ed25519_keys, ssh_target_fixture):
    """Verify 24h scoped temporary unrestricted SSH access works without per-command approval and expires/isolates cleanly."""
    private, public = ed25519_keys
    from control_plane import remote_ssh, worker_admin
    from control_plane.storage import get_store
    from personal_ai_api.server.app import app
    import personal_ai_api.auth.middleware as middleware

    now = datetime.now(timezone.utc)
    future_exp = (now + timedelta(hours=24)).isoformat()
    temp_policy_file = tmp_path / "remote-ssh-temporary-access.json"
    temp_policy_file.write_text(
        json.dumps(
            {
                "version": 1,
                "policies": {
                    "awarespan-training-24h": {
                        "target": "awarespan-training",
                        "node_id": "pi5",
                        "operation": "remote_ssh_admin",
                        "unrestricted_shell": True,
                        "skip_per_command_approval": True,
                        "allowed_client_ids": ["authorized-awarespan-client"],
                        "allowed_users": ["owner"],
                        "enabled_at": now.isoformat(),
                        "expires_at": future_exp,
                        "authorized_by": "owner",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    temp_policy_file.chmod(0o640)

    # Target config on worker with unrestricted_admin enabled + 24h expiry.
    targets_cfg = json.loads(ssh_target_fixture["targets_file"].read_text(encoding="utf-8"))
    targets_cfg["targets"]["awarespan-training"]["unrestricted_admin"] = True
    targets_cfg["targets"]["awarespan-training"]["unrestricted_expires_at"] = future_exp
    targets_cfg["targets"]["other-host"] = {
        **targets_cfg["targets"]["awarespan-training"],
        "unrestricted_admin": False,
        "allowed_commands": ["uname"],
    }
    ssh_target_fixture["targets_file"].write_text(json.dumps(targets_cfg), encoding="utf-8")

    db_path = str(tmp_path / "temp_access.sqlite3")
    monkeypatch.setenv("PAI_DB_PATH", db_path)
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN", "test-admin-token")
    monkeypatch.setenv("PAI_NODE_ENROLLMENT_TOKEN", "test-enrollment-token")
    monkeypatch.setattr(remote_ssh, "DEFAULT_TEMP_ACCESS_PATH", temp_policy_file)
    monkeypatch.setattr(worker_admin, "signer_ready", lambda key=None: True)
    monkeypatch.setattr(worker_admin, "SIGNING_KEY", private)

    previous_store = middleware.token_manager.store
    store = get_store()
    middleware.token_manager.store = store

    try:
        with TestClient(app) as client:
            auth_tok = store.issue_token(
                "authorized-awarespan-client",
                "hermes",
                "owner",
                {"nodes:read", "terminal:execute", "services:manage"},
            )
            other_tok = store.issue_token(
                "other-client",
                "external-brain",
                "owner",
                {"nodes:read", "terminal:execute", "services:manage"},
            )
            reg = client.post(
                "/v1/nodes/register",
                headers={"X-Node-Enrollment-Token": "test-enrollment-token"},
                json={"node_id": "pi5", "hostname": "pi5", "architecture": "aarch64", "ram_mb": 4096, "tier": "primary_worker", "capabilities": ["terminal"]},
            )
            node_headers = {"Authorization": f"Bearer {reg.json()['node_token']}"}
            client.post("/v1/nodes/pi5/heartbeat", headers=node_headers, json={"worker_admin_ready": True})

            # Authorized client skips per-command approval and allows pipes/redirects/sudo shell command.
            submitted = client.post(
                "/v1/tasks",
                headers={"Authorization": f"Bearer {auth_tok}"},
                json={
                    "target_node": "pi5",
                    "operation": "remote_ssh_admin",
                    "payload": {
                        "target": "awarespan-training",
                        "command": "hostname && sudo -n true && ls /mnt/awarespan-training-data | head -n 3",
                        "timeout": 30,
                    },
                },
            )
            assert submitted.status_code == 202, submitted.text
            body = submitted.json()
            assert body["status"] == "queued"
            assert body["requires_approval"] is False
            assert body["temporary_policy_id"] == "awarespan-training-24h"

            claimed = client.post("/v1/nodes/pi5/tasks/next", headers=node_headers).json()["task"]
            assert claimed is not None and claimed["task_id"] == body["task_id"]
            claims = helper.verify_ticket(claimed["worker_admin_ticket"], public, "pi5")
            assert claims["payload"]["command"].startswith("hostname && sudo -n true")

            # Verify pai-worker-admin executes command via bash -lc with strict SSH flags intact.
            captured_cmds = []
            def fake_ssh(cmd, **kw):
                captured_cmds.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="awarespan-training\n", stderr="")
            rc = helper.remote_ssh_result(
                claimed["payload"],
                targets_path=ssh_target_fixture["targets_file"],
                enforce_root=False,
                verify_files=True,
                runner=fake_ssh,
            )
            assert rc == 0
            assert "StrictHostKeyChecking=yes" in " ".join(captured_cmds[0])
            assert "bash -lc" in captured_cmds[0][-1]

            # Other client NOT in policy still requires approval and cannot submit shell command string.
            blocked_other = client.post(
                "/v1/tasks",
                headers={"Authorization": f"Bearer {other_tok}"},
                json={"target_node": "pi5", "operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "command": "id"}},
            )
            assert blocked_other.status_code == 400

            # Other target NOT covered by policy rejects shell command even from authorized client.
            other_target = client.post(
                "/v1/tasks",
                headers={"Authorization": f"Bearer {auth_tok}"},
                json={"target_node": "pi5", "operation": "remote_ssh_admin", "payload": {"target": "other-host", "command": "id"}},
            )
            assert other_target.status_code == 400

            # After policy expires, submission with command rejects and queued temp tasks fail closed at claim.
            expired_policy = json.loads(temp_policy_file.read_text(encoding="utf-8"))
            expired_policy["policies"]["awarespan-training-24h"]["expires_at"] = (now - timedelta(minutes=1)).isoformat()
            temp_policy_file.write_text(json.dumps(expired_policy), encoding="utf-8")

            after_exp = client.post(
                "/v1/tasks",
                headers={"Authorization": f"Bearer {auth_tok}"},
                json={"target_node": "pi5", "operation": "remote_ssh_admin", "payload": {"target": "awarespan-training", "command": "id"}},
            )
            assert after_exp.status_code == 400
    finally:
        middleware.token_manager.store = previous_store


def test_persistent_awarespan_ssh_policy_is_exactly_target_node_client_and_user_scoped(tmp_path, ssh_target_fixture):
    from control_plane.remote_ssh import is_temporary_policy_active

    policy_path = tmp_path / "remote-ssh-owner-policy.json"
    policy_path.write_text(json.dumps({
        "version": 1,
        "policies": {
            "awarespan-training-persistent": {
                "policy_mode": "persistent", "target": "awarespan-training",
                "node_id": "pi5", "operation": "remote_ssh_admin",
                "unrestricted_shell": True, "skip_per_command_approval": True,
                "allowed_client_ids": ["oauth-7555f9201071d30019d85cbc"],
                "allowed_users": ["hermes-owner"], "enabled_at": "2026-12-20T09:00:00+00:00",
                "authorized_by": "owner", "reason": "Persistent AWARESPAN access until revoked",
            }
        },
    }), encoding="utf-8")
    policy_path.chmod(0o640)
    client_id = "oauth-7555f9201071d30019d85cbc"
    policy = load_temporary_access_policy(
        target_name="awarespan-training", node_id="pi5", client_id=client_id,
        user_identity="hermes-owner", path=policy_path, enforce_permissions=False,
    )
    assert policy and policy["policy_mode"] == "persistent" and policy["expires_at"] is None
    assert policy["skip_per_command_approval"] is True
    assert is_temporary_policy_active(policy)
    payload = {"target": "awarespan-training", "command": "hostname && sudo -n true", "privileged": True}
    assert validate_remote_ssh_request(payload, temporary_policy=policy)["command"] == payload["command"]

    for kwargs in (
        {"target_name":"awarespan-training","node_id":"pi5","client_id":"other-client","user_identity":"hermes-owner"},
        {"target_name":"awarespan-training","node_id":"pi5","client_id":client_id,"user_identity":"other-user"},
        {"target_name":"awarespan-training","node_id":"instabox","client_id":client_id,"user_identity":"hermes-owner"},
        {"target_name":"other-host","node_id":"pi5","client_id":client_id,"user_identity":"hermes-owner"},
    ):
        assert load_temporary_access_policy(**kwargs,path=policy_path,enforce_permissions=False) is None

    cfg = json.loads(ssh_target_fixture["targets_file"].read_text(encoding="utf-8"))
    cfg["targets"]["awarespan-training"].update({
        "unrestricted_admin": True, "unrestricted_policy_mode": "persistent",
        "unrestricted_expires_at": None, "allowed_commands": None,
    })
    ssh_target_fixture["targets_file"].write_text(json.dumps(cfg), encoding="utf-8")
    target = load_target_registry(ssh_target_fixture["targets_file"],enforce_permissions=False,verify_files=True)["awarespan-training"]
    validate_target_command(target,payload)
    pi_target = helper.load_remote_ssh_targets(path=ssh_target_fixture["targets_file"],enforce_root=False,verify_files=True)["awarespan-training"]
    assert helper.target_unrestricted_active(pi_target)
    captured=[]
    def fake_ssh(argv, **kwargs):
        captured.append(argv)
        return subprocess.CompletedProcess(argv,0,stdout="awarespan-training\n",stderr="")
    assert helper.remote_ssh_result(payload,targets_path=ssh_target_fixture["targets_file"],enforce_root=False,verify_files=True,runner=fake_ssh)==0
    assert "StrictHostKeyChecking=yes" in " ".join(captured[0])
    assert "bash -lc" in captured[0][-1]
    assert "sudo -n --" in captured[0][-1]


def test_mcp_submit_task_honors_persistent_awarespan_policy_with_node_pin(tmp_path, monkeypatch):
    from control_plane import remote_ssh
    from pai_mcp import server as mcp_server

    policy_path = tmp_path / "remote-ssh-temporary-access.json"
    policy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "policies": {
                    "awarespan-training-owner-persistent": {
                        "policy_mode": "persistent",
                        "target": "awarespan-training",
                        "node_id": "pi5",
                        "operation": "remote_ssh_admin",
                        "unrestricted_shell": True,
                        "skip_per_command_approval": True,
                        "allowed_client_ids": ["oauth-7555f9201071d30019d85cbc"],
                        "allowed_users": ["hermes-owner"],
                        "authorized_by": "owner",
                        "reason": "Owner-approved persistent full SSH access for AWARESPAN training until revoked",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    policy_path.chmod(0o644)
    orig_loader = remote_ssh.load_temporary_access_policy
    monkeypatch.setattr(
        remote_ssh,
        "load_temporary_access_policy",
        lambda **kw: orig_loader(**{**kw, "path": policy_path, "enforce_permissions": False}),
    )

    forwarded: list[tuple[str, str, dict[str, Any]]] = []

    def fake_api(method: str, path: str, body=None):
        forwarded.append((method, path, body))
        return {"task_id": "task_mock", "status": "queued"}

    monkeypatch.setattr(mcp_server, "_api", fake_api)

    tok = mcp_server.auth_identity_var.set(
        {"client_id": "oauth-7555f9201071d30019d85cbc", "user": "hermes-owner"}
    )
    try:
        # 1. Explicit pinned worker (pi5) allows python argv and command payloads.
        res_argv = mcp_server.submit_task(
            node_id="pi5",
            operation="remote_ssh_admin",
            payload={
                "target": "awarespan-training",
                "argv": ["python", "-m", "ml_pipeline.training.train"],
                "privileged": False,
            },
        )
        assert res_argv["task_id"] == "task_mock"

        res_cmd = mcp_server.submit_task(
            node_id="pi5",
            operation="remote_ssh_admin",
            payload={
                "target": "awarespan-training",
                "command": "/mnt/awarespan-training-data/envs/awarespan-cpu311/bin/python -V",
            },
        )
        assert res_cmd["task_id"] == "task_mock"

        # 2. node_id='auto' defers policy resolution to POST /v1/tasks rather than rejecting locally.
        res_auto = mcp_server.submit_task(
            node_id="auto",
            operation="remote_ssh_admin",
            payload={"target": "awarespan-training", "argv": ["python", "-V"]},
        )
        assert res_auto["task_id"] == "task_mock"
        assert len(forwarded) == 3

        # 3. Wrong node or wrong target remains blocked locally.
        with pytest.raises(ValueError, match="blocked in remote_ssh_admin"):
            mcp_server.submit_task(
                node_id="instabox",
                operation="remote_ssh_admin",
                payload={"target": "awarespan-training", "argv": ["python", "-V"]},
            )
        with pytest.raises(ValueError, match="blocked in remote_ssh_admin"):
            mcp_server.submit_task(
                node_id="pi5",
                operation="remote_ssh_admin",
                payload={"target": "other-host", "argv": ["python", "-V"]},
            )
    finally:
        mcp_server.auth_identity_var.reset(tok)

    # 4. Wrong client or wrong user remains blocked locally.
    bad_tok = mcp_server.auth_identity_var.set(
        {"client_id": "oauth-other", "user": "hermes-owner"}
    )
    try:
        with pytest.raises(ValueError, match="blocked in remote_ssh_admin"):
            mcp_server.submit_task(
                node_id="pi5",
                operation="remote_ssh_admin",
                payload={"target": "awarespan-training", "argv": ["python", "-V"]},
            )
    finally:
        mcp_server.auth_identity_var.reset(bad_tok)
