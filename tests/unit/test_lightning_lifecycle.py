import json, subprocess, threading
import pytest
from control_plane.storage import SQLiteStore
from control_plane.cloud.lightning import (
    Lifecycle,
    Policy,
    NODE,
    configured_policy,
    manager,
)
from control_plane.cloud.lightning_provider import Provider, classify
from control_plane.remote_ssh import classify_ssh_failure


class FakeProvider:
    def __init__(self, clock):
        self.clock = clock
        self.running = False
        self.starts = 0
        self.stops = 0
        self.free = True
        self.fail_stop = False
        self.machine = "cpu-4"

    def call(self, operation):
        if operation == "status":
            return {
                "ok": True,
                "status": "running" if self.running else "stopped",
                "studio_id": "fixture-owned-studio",
                "machine": self.machine,
            }
        if operation == "eligibility":
            return {
                "ok": True,
                "free_eligible": self.free,
                "studio_id": "fixture-owned-studio",
                "machine": "cpu-4",
                "account_verified": True,
                "repeated_free_sessions_verified": True,
                "verified_at": self.clock[0],
                "eligible_until": self.clock[0] + 120,
            }
        if operation == "start":
            self.starts += 1
            self.running = True
            return {"ok": True}
        if operation == "stop":
            self.stops += 1
            if self.fail_stop:
                raise RuntimeError("unavailable")
            self.running = False
            return {"ok": True}
        if operation == "ssh_ready":
            return {"ok": True, "ready": True}
        if operation == "worker_start":
            return {"ok": True}
        raise AssertionError(operation)


def setup(tmp_path):
    clock = [100000.0]
    store = SQLiteStore(str(tmp_path / "control.sqlite3"))
    store.register_node(
        {
            "node_id": NODE,
            "hostname": "fixture",
            "architecture": "x86_64",
            "ram_mb": 1000,
            "capabilities": ["terminal"],
        }
    )
    provider = FakeProvider(clock)
    m = Lifecycle(
        store, provider, Policy(enabled=True, auto_wake=True), lambda: clock[0]
    )
    return store, provider, m, clock


def task(store, id="task_fixture", operation="exec", approved=True):
    store.create_task(
        {
            "task_id": id,
            "target_node": NODE,
            "operation": operation,
            "payload": {"argv": ["true"]}
            if operation == "exec"
            else {"action": "start"},
            "required_scope": "terminal:execute",
            "client_id": "client",
            "user_identity": "owner",
            "requires_approval": True,
            "approved": approved,
            "status": "queued",
            "timeout_seconds": 300,
        }
    )
    if approved:
        assert store.approve_task(id)


def test_unknown_billing_blocks_start(tmp_path):
    store, p, m, clock = setup(tmp_path)
    task(store)
    p.free = None
    m.tick()
    assert m.view()["state"] == "BILLING_BLOCKED"
    assert p.starts == 0
    assert m.admission() == "free_eligibility_unknown"


def test_wake_dedup_and_restart_deadline(tmp_path):
    store, p, m, clock = setup(tmp_path)
    task(store)
    m.tick()
    deadline = m.record()["stop_at"]
    m.tick()
    assert p.starts == 1 and m.view()["state"] == "READY"
    recovered = Lifecycle(SQLiteStore(store.path), p, m.policy, lambda: clock[0])
    recovered.tick()
    assert recovered.record()["stop_at"] == deadline and p.starts == 1


def test_deadline_drain_checkpoint_stop_without_four_hours(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store)
    m.tick()
    c[0] += 12600
    m.tick()
    assert m.view()["state"] == "DRAINING"
    assert m.admission() == "lightning_not_accepting_work"
    c[0] += 600
    m.tick()
    assert m.record()["checkpoint_requested"]
    assert m.record()["artifact_sync_verified"] is False
    c[0] += 300
    m.tick()
    assert m.view()["state"] == "STOPPED" and p.stops == 1


def test_idle_shutdown_and_unknown_manual_session_fail_closed(tmp_path):
    store, p, m, c = setup(tmp_path)
    p.running = True
    m.tick()
    assert p.stops == 1 and m.view()["state"] == "STOPPED"
    task(store)
    m.tick()
    with store.connect() as db:
        db.execute("UPDATE tasks SET status='completed' WHERE task_id='task_fixture'")
    c[0] += 601
    m.tick()
    assert p.stops == 2


def test_shutdown_retry_bounded_and_owner_alert(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store)
    m.tick()
    p.fail_stop = True
    c[0] += 13500
    for _ in range(10):
        m.tick()
        c[0] += 100
    assert (
        p.stops == 3
        and m.view()["owner_attention_required"]
        and m.view()["state"] == "ERROR"
    )


def test_machine_change_and_backwards_clock_stop(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store)
    m.tick()
    p.machine = "l4"
    m.tick()
    assert p.stops == 1
    p.machine = "cpu-4"
    m.tick()
    c[0] -= 100
    m.tick()
    assert p.stops == 2


def test_no_unapproved_start_or_silent_task_replay(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store, approved=False)
    m.tick()
    assert p.starts == 0
    assert store.get_task("task_fixture")["status"] == "approval_required"
    assert store.get_task("task_fixture")["approved"] is False


def test_policy_hard_deadlines_and_invalid_config(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        Policy(stop_seconds=17640)
    with pytest.raises(ValueError):
        Policy(stop_seconds=14000)
    file = tmp_path / "policy"
    file.write_text(json.dumps({"enabled": False, "auto_wake": False}))
    file.chmod(0o640)
    monkeypatch.setenv("CONEALE_LIGHTNING_POLICY", str(file))
    assert not configured_policy().enabled
    file.chmod(0o666)
    with pytest.raises(ValueError):
        configured_policy()


def test_stopped_gateway_message_precedes_publickey_failure():
    message = (
        'Studio "scratch-studio-devbox" is not running. Permission denied (publickey).'
    )
    assert classify(255, "", message) == "studio_stopped"
    assert classify_ssh_failure(255, message) == "remote_ssh_studio_stopped"


def test_current_cli_never_infers_free_from_catalog_or_balance():
    def forbidden(*args, **kwargs):
        raise AssertionError("Unverified start must not issue a command")

    p = Provider(forbidden)
    assert p.call("eligibility")["free_eligible"] is None
    assert p.call("start")["ok"] is False


def test_provider_cli_uses_fixed_target_and_sanitizes_errors():
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv,
            10,
            '{"error":{"message":"secret","code":"TEMPORARILY_UNAVAILABLE"}}',
            "",
        )

    result = Provider(run).call("status")
    assert result == {"ok": False, "reason": "provider_temporarily_unavailable"}
    assert calls[0][1:4] == ["studio", "get", "scratch-studio-devbox"]
    assert "secret" not in json.dumps(result)


def test_existing_worker_cannot_claim_lifecycle_task(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store, operation="node_lifecycle")
    assert store.claim_next_task(NODE) is None


def test_cgroup_limits_are_real_and_missing_limits_unknown(tmp_path):
    from node_agent.core.resource_limits import limits

    assert limits(tmp_path)["cgroup_limits_verified"] is False
    for name, value in [
        ("cpu.max", "100000 100000"),
        ("memory.max", "1073741824"),
        ("memory.current", "536870912"),
    ]:
        (tmp_path / name).write_text(value)
    result = limits(tmp_path)
    assert (
        result["effective_cpu_count"] == 1
        and result["memory_limit_bytes"] == 1073741824
        and result["cgroup_limits_verified"]
    )


def test_concurrent_start_is_single_and_ambiguous_start_not_replayed(tmp_path):
    store, p, m, c = setup(tmp_path)
    task(store)
    threads = [threading.Thread(target=m.tick) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert p.starts == 1
    p.running = False
    m.state(m.record(), "STARTING")
    m.tick()
    assert p.starts == 1
    c[0] += 601
    m.tick()
    assert p.starts == 1 and m.record()["state"] == "ERROR"


def test_admission_rejects_long_workload_and_expired_evidence(tmp_path):
    store, p, m, c = setup(tmp_path)
    assert m.admission(13000) == "insufficient_free_session_time"
    assert not m.valid_proof(
        {
            "free_eligible": True,
            "machine": "cpu-4",
            "account_verified": True,
            "studio_id": "x",
            "repeated_free_sessions_verified": True,
            "verified_at": c[0] - 61,
            "eligible_until": c[0] + 3600,
        }
    )


def test_registration_is_discoverable_but_disabled_and_never_auto_selected(
    tmp_path, monkeypatch
):
    from control_plane.cloud.lightning import overlay
    from control_plane.execution_placement import explain_worker_placement

    file = tmp_path / "policy.json"
    file.write_text('{"enabled":false,"auto_wake":false}')
    file.chmod(0o640)
    monkeypatch.setenv("CONEALE_LIGHTNING_POLICY", str(file))
    store = SQLiteStore(str(tmp_path / "state.db"))
    manager(store)
    node = overlay(store.list_nodes(), store)[0]
    assert node["node_id"] == NODE and node["status"] == "unknown"
    assert node["ram_mb"] == 0 and node["metadata"]["gpu_verified"] is False
    node["status"] = "online"
    assert explain_worker_placement([node])["selected_node"] is None
