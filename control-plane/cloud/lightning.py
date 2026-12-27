"""Oracle-managed Lightning lifecycle; ordinary work stays in the existing node agent.

Free eligibility is evidence, not a credit balance or a zero catalog price. The
current CLI lacks a verified account-admission contract: its bridge fails closed.
"""

from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import fcntl, json, os, socket, stat, time
from pathlib import Path

NODE = "lightning-01"
STATES = {
    "UNKNOWN",
    "STOPPED",
    "STARTING",
    "SSH_INITIALIZING",
    "READY",
    "BUSY",
    "DRAINING",
    "STOPPING",
    "ERROR",
    "BILLING_BLOCKED",
}


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    auto_wake: bool = False
    drain_seconds: int = 12600
    checkpoint_seconds: int = 13200
    stop_seconds: int = 13500
    hard_seconds: int = 14400
    idle_seconds: int = 600
    startup_seconds: int = 600

    def __post_init__(self):
        if not (
            0
            < self.drain_seconds
            < self.checkpoint_seconds
            < self.stop_seconds
            <= 13500
            < self.hard_seconds
            <= 14400
        ):
            raise ValueError("Unsafe free-session deadlines")
        if not 30 <= self.idle_seconds <= 3600 or not 30 <= self.startup_seconds <= 900:
            raise ValueError("Unsafe lifecycle timeouts")


def configured_policy():
    p = Path(
        os.environ.get("CONEALE_LIGHTNING_POLICY", "/etc/personal-ai/lightning.json")
    )
    if not p.exists():
        return None
    s = p.lstat()
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_mode & 0o022
        or (os.geteuid() == 0 and s.st_uid != 0)
    ):
        raise ValueError("Unsafe Lightning policy file")
    raw = p.read_bytes()
    if len(raw) > 8192:
        raise ValueError("Lightning policy too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) - set(Policy.__dataclass_fields__):
        raise ValueError("Unknown Lightning policy fields")
    for k in ["enabled", "auto_wake"]:
        if k in data and type(data[k]) is not bool:
            raise ValueError("Invalid lifecycle flag")
    return Policy(**data)


class Bridge:
    def __init__(self, path="/run/coneale-lightning/provider.sock"):
        self.path = path

    def call(self, operation):
        if operation not in {
            "status",
            "eligibility",
            "start",
            "stop",
            "ssh_ready",
            "worker_start",
            "auth_status",
        }:
            raise ValueError("Unknown provider operation")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(35)
            s.connect(self.path)
            s.sendall(json.dumps({"operation": operation}).encode() + b"\n")
            s.shutdown(socket.SHUT_WR)
            chunks = []
            size = 0
            while True:
                b = s.recv(4096)
                if not b:
                    break
                size += len(b)
                if size > 16384:
                    raise ValueError("Oversized provider response")
                chunks.append(b)
        data = json.loads(b"".join(chunks))
        if not isinstance(data, dict):
            raise ValueError("Invalid provider response")
        if not data.get("ok"):
            raise RuntimeError(str(data.get("reason", "provider_unavailable"))[:100])
        return data


class Lifecycle:
    def __init__(self, store, provider=None, policy=None, clock=time.time):
        self.store = store
        self.provider = provider or Bridge()
        self.policy = policy or Policy()
        self.clock = clock
        with store.connect() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS managed_node_sessions(node_id TEXT PRIMARY KEY,record TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS managed_node_events(id INTEGER PRIMARY KEY AUTOINCREMENT,node_id TEXT NOT NULL,at REAL NOT NULL,event TEXT NOT NULL);""")
            db.execute(
                "INSERT OR IGNORE INTO managed_node_sessions VALUES(?,?)",
                (
                    NODE,
                    json.dumps(
                        {
                            "state": "UNKNOWN",
                            "last_active_at": clock(),
                            "stop_attempts": 0,
                        }
                    ),
                ),
            )

    def record(self):
        with self.store.connect() as db:
            return json.loads(
                db.execute(
                    "SELECT record FROM managed_node_sessions WHERE node_id=?", (NODE,)
                ).fetchone()[0]
            )

    def save(self, record, event=None):
        record["updated_at"] = self.clock()
        with self.store.connect() as db:
            db.execute(
                "UPDATE managed_node_sessions SET record=? WHERE node_id=?",
                (json.dumps(record), NODE),
            )
            if event:
                db.execute(
                    "INSERT INTO managed_node_events(node_id,at,event) VALUES(?,?,?)",
                    (NODE, self.clock(), event),
                )
                db.execute(
                    "DELETE FROM managed_node_events WHERE node_id=? AND id NOT IN(SELECT id FROM managed_node_events WHERE node_id=? ORDER BY id DESC LIMIT 500)",
                    (NODE, NODE),
                )

    def state(self, record, value, reason=None):
        changed = record.get("state") != value or record.get("reason") != reason
        record.update(state=value, reason=reason)
        self.save(record, reason or value if changed else None)

    def events(self):
        with self.store.connect() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT at,event FROM managed_node_events WHERE node_id=? ORDER BY id DESC LIMIT 50",
                    (NODE,),
                )
            ]

    def view(self):
        r = self.record()
        return {
            **r,
            "provider": "lightning",
            "node_id": NODE,
            "machine_type": "cpu-4",
            "gpu_verified": False,
            "remaining_seconds": max(0, int(r["stop_at"] - self.clock()))
            if r.get("stop_at")
            else None,
            "auto_wake": self.policy.enabled and self.policy.auto_wake,
            "idle_seconds": self.policy.idle_seconds,
            "billing_policy": "free_only",
            "events": self.events(),
        }

    def admission(self, seconds=300):
        r = self.record()
        if seconds + 120 >= self.policy.drain_seconds:
            return "insufficient_free_session_time"
        if not self.policy.enabled:
            return "lightning_management_disabled"
        if r["state"] in {"DRAINING", "STOPPING", "ERROR"}:
            return "lightning_not_accepting_work"
        if r.get("stop_at") and self.clock() + seconds + 120 >= r["stop_at"]:
            return "insufficient_free_session_time"
        if (
            r["state"] in {"READY", "BUSY"}
            and r.get("billing_verified")
            and r.get("stop_at")
        ):
            return None
        if not self.policy.auto_wake:
            return "automatic_wake_disabled"
        try:
            proof = self.provider.call("eligibility")
        except (OSError, ValueError, RuntimeError):
            return "provider_or_authentication_unavailable"
        if not self.valid_proof(proof):
            return "free_eligibility_unknown"
        return None

    def valid_proof(self, proof):
        return (
            proof.get("free_eligible") is True
            and proof.get("studio_id")
            and proof.get("machine") == "cpu-4"
            and proof.get("account_verified") is True
            and proof.get("repeated_free_sessions_verified") is True
            and type(proof.get("verified_at")) in (int, float)
            and 0 <= self.clock() - proof["verified_at"] <= 60
            and type(proof.get("eligible_until")) in (int, float)
            and math.isfinite(proof["eligible_until"])
            and proof["eligible_until"] > self.clock() + 60
        )

    def queued_and_active(self):
        with self.store.connect() as db:
            pending = db.execute(
                "SELECT task_id,timeout_seconds,operation,payload_json FROM tasks WHERE target_node=? AND status IN('queued','waiting_for_worker') AND (requires_approval=0 OR approved=1) ORDER BY created_at",
                (NODE,),
            ).fetchall()
            active = db.execute(
                "SELECT task_id,status FROM tasks WHERE target_node=? AND status IN('running','cancelling') AND operation<>'node_lifecycle'",
                (NODE,),
            ).fetchall()
        return pending, active

    def stop(self, r, reason):
        self.state(r, "STOPPING", reason)
        if self.clock() < r.get("next_stop_retry", 0):
            return
        if r.get("stop_attempts", 0) >= 3:
            r["owner_attention_required"] = True
            self.state(r, "ERROR", "shutdown_unconfirmed_owner_attention_required")
            if r.get("manual_stop_task"):
                self.store.finish_task(
                    r.pop("manual_stop_task"),
                    {
                        "returncode": 1,
                        "failure_reason": "provider_shutdown_unconfirmed",
                    },
                )
                self.save(r)
            return
        r["stop_attempts"] = r.get("stop_attempts", 0) + 1
        r["next_stop_retry"] = self.clock() + [10, 30, 90][r["stop_attempts"] - 1]
        self.save(r)
        try:
            self.provider.call("stop")
            status = self.provider.call("status")
            if status.get("status") == "stopped":
                r.update(
                    stop_at=None,
                    session_started_at=None,
                    billing_verified=False,
                    stop_attempts=0,
                    owner_attention_required=False,
                )
                self.state(r, "STOPPED", "provider_confirmed_stopped")
                if r.get("manual_stop_task"):
                    self.store.finish_task(
                        r.pop("manual_stop_task"),
                        {"returncode": 0, "verification": "Provider confirmed stopped"},
                    )
                    self.save(r)
            else:
                self.save(r, "shutdown_pending_confirmation")
        except (OSError, ValueError, RuntimeError):
            self.save(r, "shutdown_request_failed")

    def fail_manual_start(self, r):
        if r.get("manual_start_task"):
            self.store.finish_task(
                r.pop("manual_start_task"),
                {"returncode": 1, "failure_reason": "free_eligibility_unknown"},
            )
            self.save(r)

    def tick(self):
        # One cross-process lease: no duplicate starts even across API workers.
        lock = Path(self.store.path).parent / "lightning-lifecycle.lock"
        with lock.open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            self._tick()

    def _tick(self):
        r = self.record()
        now = self.clock()
        pending, active = self.queued_and_active()
        for task in pending:
            if task["operation"] != "node_lifecycle":
                continue
            if r.get("manual_start_task"):
                break
            with self.store.connect() as db:
                claimed = db.execute(
                    "UPDATE tasks SET status='running',claimed_at=?,updated_at=? WHERE task_id=? AND status IN('queued','waiting_for_worker') AND approved=1",
                    (
                        datetime.now(timezone.utc).isoformat(),
                        datetime.now(timezone.utc).isoformat(),
                        task["task_id"],
                    ),
                )
            if claimed.rowcount != 1:
                continue
            command = json.loads(task["payload_json"])
            if command.get("action") == "stop":
                for active_task in active:
                    self.store.cancel_task(active_task["task_id"])
                r["manual_stop_task"] = task["task_id"]
                self.save(r)
                self.stop(r, "owner_approved_stop")
                return
            r["manual_start_task"] = task["task_id"]
            self.save(r)
            break
        if not self.policy.enabled and not r.get("stop_at"):
            if r.get("manual_start_task"):
                self.store.finish_task(
                    r.pop("manual_start_task"),
                    {
                        "returncode": 1,
                        "failure_reason": "lightning_management_disabled",
                    },
                )
                self.save(r)
            return
        try:
            observed = self.provider.call("status")
        except (OSError, ValueError, RuntimeError):
            if r.get("stop_at") and now >= r["stop_at"]:
                self.stop(r, "deadline_provider_state_unknown")
            else:
                self.state(r, "ERROR", "provider_or_authentication_unavailable")
            return
        r["provider_state"] = observed.get("status", "unknown")
        r["last_provider_check"] = now
        if observed.get("status") == "stopped":
            if r["state"] in {"STARTING", "SSH_INITIALIZING"} and r.get("stop_at"):
                if now < r.get("startup_deadline", 0):
                    self.save(r, "waiting_for_provider_transition_no_replay")
                    return
                r.update(stop_at=None, billing_verified=False)
                self.state(r, "ERROR", "start_transition_timed_out_no_automatic_replay")
                self.fail_manual_start(r)
                return
            if r.get("stop_at"):
                r.update(stop_at=None, billing_verified=False, session_started_at=None)
            self.state(r, "STOPPED", "provider_confirmed_stopped")
            if not pending or not (self.policy.auto_wake or r.get("manual_start_task")):
                return
            try:
                proof = self.provider.call("eligibility")
            except (OSError, ValueError, RuntimeError):
                self.state(r, "BILLING_BLOCKED", "free_eligibility_unknown")
                self.fail_manual_start(r)
                return
            if not self.valid_proof(proof):
                self.state(r, "BILLING_BLOCKED", "free_eligibility_unknown")
                self.fail_manual_start(r)
                return
            # Persist conservative request-time deadline BEFORE issuing start.
            r.update(
                session_started_at=now,
                stop_at=now + self.policy.stop_seconds,
                billing_verified=True,
                studio_id=proof["studio_id"],
                last_active_at=now,
                startup_deadline=now + self.policy.startup_seconds,
                worker_launch_attempted=False,
                stop_attempts=0,
                next_stop_retry=0,
            )
            self.state(r, "STARTING", "authorized_free_session_start")
            try:
                self.provider.call("start")
            except (OSError, ValueError, RuntimeError):
                self.save(r, "start_result_unknown_no_automatic_replay")
            return
        if r.get("studio_id") and observed.get("studio_id") != r["studio_id"]:
            self.state(
                r,
                "BILLING_BLOCKED",
                "studio_identity_mismatch_owner_attention_required",
            )
            return
        if not r.get("stop_at") or not r.get("billing_verified"):
            self.stop(r, "unknown_manual_session_age_or_billing")
            return
        if observed.get("machine") != "cpu-4":
            self.stop(r, "machine_not_verified_free_cpu")
            return
        started = r["session_started_at"]
        if now < started:
            r["next_stop_retry"] = 0
            self.stop(r, "controller_clock_moved_backwards")
            return
        if now >= r["stop_at"]:
            for task in active:
                self.store.cancel_task(task["task_id"])
            self.stop(r, "mandatory_free_deadline")
            return
        if now >= started + self.policy.drain_seconds:
            r["checkpoint_requested"] = True
            r["checkpoint_task_ids"] = [t["task_id"] for t in active]
            r["artifact_sync_verified"] = False
            self.state(
                r,
                "DRAINING",
                "finalize_checkpoints_and_artifacts"
                if now >= started + self.policy.checkpoint_seconds
                else "free_session_draining",
            )
            return
        if active:
            r["last_active_at"] = now
            self.state(r, "BUSY")
            return
        if (
            not pending
            and now - r.get("last_active_at", now) >= self.policy.idle_seconds
        ):
            self.stop(r, "idle_shutdown")
            return
        if (
            r.get("startup_deadline")
            and now > r["startup_deadline"]
            and r["state"] in {"STARTING", "SSH_INITIALIZING"}
        ):
            self.stop(r, "startup_timeout")
            return
        try:
            ready = self.provider.call("ssh_ready").get("ready") is True
        except (OSError, ValueError, RuntimeError):
            ready = False
        if not ready:
            self.state(r, "SSH_INITIALIZING", "waiting_for_ssh")
            return
        r["last_ssh_health"] = now
        node = self.store.get_node(NODE)
        if not node or node.get("status") != "online":
            self.state(r, "SSH_INITIALIZING", "waiting_for_enrolled_worker")
            if not r.get("worker_launch_attempted"):
                r["worker_launch_attempted"] = True
                self.save(r)
                try:
                    self.provider.call("worker_start")
                except (OSError, ValueError, RuntimeError):
                    self.save(r, "worker_service_not_provisioned")
            return
        self.state(r, "READY")
        if r.get("manual_start_task"):
            self.store.finish_task(
                r.pop("manual_start_task"),
                {
                    "returncode": 0,
                    "verification": "Provider, SSH and enrolled worker ready",
                },
            )
            self.save(r)


def manager(store=None):
    invalid = False
    try:
        policy = configured_policy()
    except (OSError, ValueError, TypeError):
        policy = Policy()
        invalid = True
    if policy is None:
        return None
    if store is None:
        from control_plane.storage import get_store

        store = get_store()
    if store.get_node(NODE) is None:
        store.register_node(
            {
                "node_id": NODE,
                "hostname": "scratch-studio-devbox",
                "architecture": "x86_64",
                "ram_mb": 0,
                "tier": "provider_managed_worker",
                "capabilities": ["terminal", "context"],
                "metadata": {
                    "provider_managed_external": True,
                    "reported_cpu_count": 4,
                    "reported_ram_mb": 15360,
                    "cgroup_limits_verified": False,
                    "gpu_verified": False,
                    "persistent_storage_allowance_verified": False,
                },
            }
        )
        with store.connect() as db:
            db.execute("UPDATE nodes SET last_seen=NULL WHERE node_id=?", (NODE,))
    instance = Lifecycle(store, policy=policy)
    if invalid:
        r = instance.record()
        r["owner_attention_required"] = True
        instance.state(r, "BILLING_BLOCKED", "invalid_lifecycle_policy")
    return instance


def overlay(nodes, store):
    m = manager(store)
    if m is None:
        return nodes
    v = m.view()
    if not any(n["node_id"] == NODE for n in nodes):
        node = store.get_node(NODE)
        if node:
            nodes = [*nodes, node]
    result = []
    for n in nodes:
        if n["node_id"] == NODE:
            n = {**n, "managed_lifecycle": v}
            if v["state"] != "READY" and v["state"] != "BUSY":
                n["status"] = (
                    "sleeping" if v["state"] == "STOPPED" else v["state"].lower()
                )
        result.append(n)
    return result


def may_claim(store, node_id):
    if node_id != NODE:
        return True
    m = manager(store)
    if m is None or not m.policy.enabled:
        return False
    r = m.record()
    if (
        r["state"] not in {"READY", "BUSY"}
        or not r.get("billing_verified")
        or not r.get("stop_at")
    ):
        return False
    with store.connect() as db:
        row = db.execute(
            "SELECT timeout_seconds FROM tasks WHERE target_node=? AND status IN('queued','waiting_for_worker') AND operation<>'node_lifecycle' AND (requires_approval=0 OR approved=1) ORDER BY created_at LIMIT 1",
            (NODE,),
        ).fetchone()
    return bool(
        row
        and m.clock() + int(row["timeout_seconds"] or 300) + 120 < r["stop_at"]
        and m.clock() < r["session_started_at"] + m.policy.drain_seconds
    )
