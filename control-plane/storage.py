"""SQLite persistence for Personal AI control-plane state.

The database stores credential hashes only. Set PAI_DB_PATH to a persistent,
private filesystem location in production.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from control_plane.authorization.scopes import EXTERNAL_BRAIN_FORBIDDEN_SCOPES
from control_plane.execution_placement import is_control_plane_node, is_control_plane_node_id

ZERO_HASH = "0" * 64


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class SQLiteStore:
    def __init__(self, path: str | None = None):
        configured = path or os.environ.get("PAI_DB_PATH")
        self.path = configured or str(
            Path.home() / ".local/share/personal-ai/pai.sqlite3"
        )
        if self.path != ":memory:":
            self.path = str(Path(self.path).expanduser())
        if self.path != ":memory:":
            database_path = Path(self.path).expanduser()
            database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Create the database with private permissions before SQLite opens it.
            # This avoids a brief world-readable window on first startup.
            fd = os.open(database_path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            os.chmod(database_path, 0o600)
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=15000")
        try:
            yield conn
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._lock, self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS clients (
              client_id TEXT PRIMARY KEY, client_type TEXT NOT NULL, user_identity TEXT NOT NULL,
              created_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS tokens (
              token_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(client_id),
              scopes_json TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT,
              revoked INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_tokens_client ON tokens(client_id);
            CREATE TABLE IF NOT EXISTS nodes (
              node_id TEXT PRIMARY KEY, hostname TEXT NOT NULL, architecture TEXT NOT NULL,
              ram_mb INTEGER NOT NULL, tier TEXT NOT NULL, capabilities_json TEXT NOT NULL,
              tailscale_ip TEXT, node_token_hash TEXT, registered_at TEXT NOT NULL,
              last_seen TEXT, metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS tasks (
              task_id TEXT PRIMARY KEY, target_node TEXT NOT NULL, operation TEXT NOT NULL,
              payload_json TEXT NOT NULL, required_scope TEXT NOT NULL, client_id TEXT NOT NULL,
              user_identity TEXT NOT NULL, status TEXT NOT NULL, requires_approval INTEGER NOT NULL,
              approved INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              result_json TEXT, claimed_at TEXT, completed_at TEXT, error TEXT,
              trusted_execution INTEGER NOT NULL DEFAULT 0,
              approval_reason TEXT NOT NULL DEFAULT '',
              approval_consequences TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_queue ON tasks(target_node, status, created_at);
            CREATE TABLE IF NOT EXISTS audit_events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
              timestamp TEXT NOT NULL, client_id TEXT NOT NULL, user_identity TEXT NOT NULL,
              target_node TEXT NOT NULL, operation TEXT NOT NULL, target_resource TEXT NOT NULL,
              approval_status TEXT NOT NULL, result TEXT NOT NULL, client_ip TEXT,
              details_json TEXT NOT NULL, previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS context_documents (
              document_id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
              source TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            """)
            task_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(tasks)").fetchall()
            }
            if "trusted_execution" not in task_columns:
                try:
                    db.execute(
                        "ALTER TABLE tasks ADD COLUMN trusted_execution INTEGER NOT NULL DEFAULT 0"
                    )
                except sqlite3.OperationalError as exc:
                    # Another service process may complete this additive migration
                    # at the same time. Accept only that exact benign race.
                    if "duplicate column name" not in str(exc).lower():
                        raise
            for column in ("approval_reason", "approval_consequences"):
                if column not in task_columns:
                    try:
                        db.execute(
                            f"ALTER TABLE tasks ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                        )
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            raise
        if self.path != ":memory:" and os.path.exists(self.path):
            os.chmod(self.path, 0o600)

    @staticmethod
    def token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def issue_token(
        self, client_id: str, client_type: str, user: str, scopes: set[str]
    ) -> str:
        if client_type == "external-brain":
            forbidden = scopes & EXTERNAL_BRAIN_FORBIDDEN_SCOPES
            if forbidden:
                raise ValueError(
                    "external-brain tokens cannot receive privileged scopes: "
                    + ", ".join(sorted(forbidden))
                )
        raw = f"pai_{client_type}_{secrets.token_urlsafe(32)}"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO clients(client_id,client_type,user_identity,created_at,revoked) VALUES(?,?,?,?,0) "
                "ON CONFLICT(client_id) DO UPDATE SET client_type=excluded.client_type,user_identity=excluded.user_identity,revoked=0",
                (client_id, client_type, user, utcnow()),
            )
            db.execute(
                "INSERT INTO tokens(token_hash,client_id,scopes_json,created_at) VALUES(?,?,?,?)",
                (
                    self.token_hash(raw),
                    client_id,
                    canonical_json(sorted(scopes)),
                    utcnow(),
                ),
            )
            db.commit()
        return raw

    def verify_token(self, token: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT t.client_id,t.scopes_json,c.client_type,c.user_identity
                   FROM tokens t JOIN clients c ON c.client_id=t.client_id
                   WHERE t.token_hash=? AND t.revoked=0 AND c.revoked=0
                     AND (t.expires_at IS NULL OR t.expires_at > ?)""",
                (self.token_hash(token), utcnow()),
            ).fetchone()
        if not row:
            return None
        scopes = set(json.loads(row["scopes_json"]))
        if (
            row["client_type"] == "external-brain"
            and scopes & EXTERNAL_BRAIN_FORBIDDEN_SCOPES
        ):
            # Fail closed for legacy or manually altered credentials too.
            return None
        return {
            "client_id": row["client_id"],
            "client_type": row["client_type"],
            "user": row["user_identity"],
            "scopes": scopes,
        }

    def revoke_token(self, token: str) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE tokens SET revoked=1 WHERE token_hash=?",
                (self.token_hash(token),),
            )
            return cur.rowcount > 0

    def revoke_client(self, client_id: str) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE clients SET revoked=1 WHERE client_id=?", (client_id,)
            )
            return cur.rowcount > 0

    def register_node(
        self, data: dict[str, Any], node_token: str | None = None
    ) -> None:
        now = utcnow()
        token_hash = self.token_hash(node_token) if node_token else None
        with self.connect() as db:
            db.execute(
                """INSERT INTO nodes(node_id,hostname,architecture,ram_mb,tier,capabilities_json,
                   tailscale_ip,node_token_hash,registered_at,last_seen,metadata_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(node_id) DO UPDATE SET hostname=excluded.hostname,
                   architecture=excluded.architecture,ram_mb=excluded.ram_mb,tier=excluded.tier,
                   capabilities_json=excluded.capabilities_json,tailscale_ip=excluded.tailscale_ip,
                   node_token_hash=COALESCE(excluded.node_token_hash,nodes.node_token_hash),
                   last_seen=excluded.last_seen,metadata_json=excluded.metadata_json""",
                (
                    data["node_id"],
                    data.get("hostname", data["node_id"]),
                    data.get("architecture", "unknown"),
                    int(data.get("ram_mb", 0)),
                    data.get("tier", "worker"),
                    canonical_json(data.get("capabilities", [])),
                    data.get("tailscale_ip"),
                    token_hash,
                    now,
                    now,
                    canonical_json(data.get("metadata", {})),
                ),
            )

    def verify_node_token(self, node_id: str, token: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT node_token_hash FROM nodes WHERE node_id=?", (node_id,)
            ).fetchone()
        return bool(
            row
            and row["node_token_hash"]
            and secrets.compare_digest(row["node_token_hash"], self.token_hash(token))
        )

    def revoke_node(self, node_id: str) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE nodes SET node_token_hash=NULL,last_seen=NULL WHERE node_id=?",
                (node_id,),
            )
            return cur.rowcount > 0

    def heartbeat(self, node_id: str, metadata: dict[str, Any] | None = None) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE nodes SET last_seen=?,metadata_json=?,tailscale_ip=COALESCE(?,tailscale_ip) WHERE node_id=?",
                (
                    utcnow(),
                    canonical_json(metadata or {}),
                    (metadata or {}).get("tailscale_ip"),
                    node_id,
                ),
            )
            return cur.rowcount > 0

    def list_nodes(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM nodes ORDER BY node_id").fetchall()
        now = datetime.now(timezone.utc).timestamp()
        out = []
        for row in rows:
            last = row["last_seen"]
            try:
                age = now - datetime.fromisoformat(last).timestamp() if last else None
            except ValueError:
                age = None
            out.append(
                {
                    "node_id": row["node_id"],
                    "hostname": row["hostname"],
                    "architecture": row["architecture"],
                    "ram_mb": row["ram_mb"],
                    "tier": row["tier"],
                    "capabilities": json.loads(row["capabilities_json"]),
                    "tailscale_ip": row["tailscale_ip"],
                    "registered_at": row["registered_at"],
                    "last_seen": last,
                    "status": "online" if age is not None and age <= 120 else "offline",
                    "metadata": json.loads(row["metadata_json"]),
                }
            )
        return out

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        return next((n for n in self.list_nodes() if n["node_id"] == node_id), None)

    def create_task(self, task: dict[str, Any]) -> None:
        now = utcnow()
        with self.connect() as db:
            db.execute(
                """INSERT INTO tasks(task_id,target_node,operation,payload_json,required_scope,client_id,
                   user_identity,status,requires_approval,approved,created_at,updated_at,trusted_execution,
                   approval_reason,approval_consequences)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task["task_id"],
                    task["target_node"],
                    task["operation"],
                    canonical_json(task.get("payload", {})),
                    task["required_scope"],
                    task["client_id"],
                    task["user_identity"],
                    "approval_required" if task.get("requires_approval") else "queued",
                    int(task.get("requires_approval", False)),
                    int(task.get("approved", False)),
                    now,
                    now,
                    int(task.get("trusted_execution", False)),
                    str(task.get("approval_reason", ""))[:500],
                    str(task.get("approval_consequences", ""))[:500],
                ),
            )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
        return self._task_dict(row) if row else None

    def list_pending_approval(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM tasks WHERE status='approval_required' ORDER BY created_at LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [self._task_dict(row) for row in rows]

    def expire_pending_approvals(self, cutoff: str) -> list[dict[str, Any]]:
        """Atomically expire pending owner decisions older than cutoff."""
        now = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM tasks WHERE status='approval_required' AND created_at<=?",
                (cutoff,),
            ).fetchall()
            if rows:
                db.executemany(
                    "UPDATE tasks SET status='expired',error='Approval expired before owner decision',updated_at=?,completed_at=? "
                    "WHERE task_id=? AND status='approval_required'",
                    [(now, now, row["task_id"]) for row in rows],
                )
            db.commit()
        return [self._task_dict(row) for row in rows]

    @staticmethod
    def _task_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json"))
        d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
        d["requires_approval"] = bool(d["requires_approval"])
        d["approved"] = bool(d["approved"])
        d["trusted_execution"] = bool(d.get("trusted_execution", False))
        return d

    def approve_task(self, task_id: str, expires_after: str | None = None) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE tasks SET approved=1,status='queued',updated_at=? "
                "WHERE task_id=? AND status='approval_required' AND (? IS NULL OR created_at>?)",
                (utcnow(), task_id, expires_after, expires_after),
            )
            return cur.rowcount > 0

    def claim_approved_maintenance(self) -> dict[str, Any] | None:
        """Atomically claim one newly approved fixed maintenance request.

        Legacy owner_action_required rows are intentionally never consumed, so
        an old approval cannot unexpectedly execute after installing this worker.
        """
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            freshness_cutoff = (
                datetime.now(timezone.utc) - timedelta(minutes=15)
            ).isoformat()
            row = db.execute(
                "SELECT * FROM tasks WHERE target_node='oracle' AND operation='owner_maintenance' "
                "AND status='queued' AND approved=1 AND requires_approval=1 AND updated_at>? "
                "ORDER BY created_at LIMIT 1",
                (freshness_cutoff,),
            ).fetchone()
            if row is None:
                db.commit()
                return None
            changed = db.execute(
                "UPDATE tasks SET status='running',claimed_at=?,updated_at=? "
                "WHERE task_id=? AND status='queued' AND approved=1",
                (utcnow(), utcnow(), row["task_id"]),
            ).rowcount
            db.commit()
            return self.get_task(row["task_id"]) if changed == 1 else None

    def expire_approved_maintenance(self) -> list[dict[str, Any]]:
        """Expire approved deployments that were not claimed promptly."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(minutes=15)
        ).isoformat()
        now = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM tasks WHERE target_node='oracle' AND operation='owner_maintenance' "
                "AND status='queued' AND approved=1 AND requires_approval=1 AND updated_at<=?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE tasks SET status='expired',error='Approved deployment was not claimed within 15 minutes',updated_at=?,completed_at=? WHERE task_id=? AND status='queued'",
                    (now, now, row["task_id"]),
                )
            db.commit()
        return [self._task_dict(row) for row in rows]

    def fail_interrupted_maintenance(self) -> list[dict[str, Any]]:
        """Fail in-flight deployments at worker startup; never replay uncertain work."""
        now = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM tasks WHERE target_node='oracle' AND operation='owner_maintenance' "
                "AND status='running'"
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE tasks SET status='failed',error=?,updated_at=?,completed_at=? WHERE task_id=? AND status='running'",
                    ("Deployment executor restarted during an operation; no automatic replay. Inspect service health and backup.", now, now, row["task_id"]),
                )
            db.commit()
        return [self._task_dict(row) for row in rows]

    def cancel_task(self, task_id: str) -> bool:
        """Cancel only work that has not been claimed by a node.

        The conditional update shares SQLite's write lock with claim_next_task,
        so either cancellation wins before execution or the node claim wins and
        the caller must not assume the operation was stopped.
        """
        now = utcnow()
        with self.connect() as db:
            cur = db.execute(
                "UPDATE tasks SET status='cancelled',error='Cancelled by authorized owner before execution',updated_at=?,completed_at=? "
                "WHERE task_id=? AND status IN ('approval_required','queued','owner_action_required')",
                (now, now, task_id),
            )
            return cur.rowcount > 0

    def claim_next_task(self, node_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            node = db.execute("SELECT node_id,hostname,tier,tailscale_ip FROM nodes WHERE node_id=?", (node_id,)).fetchone()
            if is_control_plane_node_id(node_id) or (node and is_control_plane_node(dict(node))):
                db.commit()
                return None
            # Recover work abandoned by a crashed/rebooted node. The runner's
            # hard execution timeout is 120s; a 5-minute lease leaves margin.
            lease_cutoff = (
                datetime.now(timezone.utc) - timedelta(minutes=5)
            ).isoformat()
            db.execute(
                "UPDATE tasks SET status='queued',claimed_at=NULL,updated_at=? "
                "WHERE target_node=? AND status='running' AND claimed_at < ?",
                (utcnow(), node_id, lease_cutoff),
            )
            row = db.execute(
                "SELECT * FROM tasks WHERE target_node=? AND status='queued' AND operation<>'owner_maintenance' AND (requires_approval=0 OR approved=1) "
                "ORDER BY created_at LIMIT 1",
                (node_id,),
            ).fetchone()
            if not row:
                db.commit()
                return None
            db.execute(
                "UPDATE tasks SET status='running',claimed_at=?,updated_at=? WHERE task_id=?",
                (utcnow(), utcnow(), row["task_id"]),
            )
            db.commit()
            return self.get_task(row["task_id"])

    def finish_task(
        self, task_id: str, result: dict[str, Any], error: str | None = None
    ) -> bool:
        status = (
            "failed"
            if error or result.get("returncode", 0) not in (0, None)
            else "completed"
        )
        with self.connect() as db:
            cur = db.execute(
                "UPDATE tasks SET status=?,result_json=?,error=?,updated_at=?,completed_at=? WHERE task_id=? AND status='running'",
                (status, canonical_json(result), error, utcnow(), utcnow(), task_id),
            )
            return cur.rowcount > 0

    def append_audit(self, event: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prev = db.execute(
                "SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            previous_hash = prev["event_hash"] if prev else ZERO_HASH
            timestamp = utcnow()
            body = {
                "event_id": "evt_" + secrets.token_hex(8),
                "timestamp": timestamp,
                "client_id": event.get("client_id", "system"),
                "user_identity": event.get("user_identity", "system"),
                "target_node": event.get("target_node", ""),
                "operation": event["operation"],
                "target_resource": event.get("target_resource", ""),
                "approval_status": event.get("approval_status", "not_required"),
                "result": event.get("result", "unknown"),
                "client_ip": event.get("client_ip"),
                "details": event.get("details", {}),
            }
            event_hash = hashlib.sha256(
                (previous_hash + canonical_json(body)).encode()
            ).hexdigest()
            record = {**body, "previous_hash": previous_hash, "event_hash": event_hash}
            db.execute(
                """INSERT INTO audit_events(event_id,timestamp,client_id,user_identity,target_node,operation,
                   target_resource,approval_status,result,client_ip,details_json,previous_hash,event_hash)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record["event_id"],
                    timestamp,
                    body["client_id"],
                    body["user_identity"],
                    body["target_node"],
                    body["operation"],
                    body["target_resource"],
                    body["approval_status"],
                    body["result"],
                    body["client_ip"],
                    canonical_json(body["details"]),
                    previous_hash,
                    event_hash,
                ),
            )
            db.commit()
        return record

    def verify_audit_chain(self) -> bool:
        previous = ZERO_HASH
        with self.connect() as db:
            rows = db.execute("SELECT * FROM audit_events ORDER BY seq").fetchall()
        for row in rows:
            body = {
                "event_id": row["event_id"],
                "timestamp": row["timestamp"],
                "client_id": row["client_id"],
                "user_identity": row["user_identity"],
                "target_node": row["target_node"],
                "operation": row["operation"],
                "target_resource": row["target_resource"],
                "approval_status": row["approval_status"],
                "result": row["result"],
                "client_ip": row["client_ip"],
                "details": json.loads(row["details_json"]),
            }
            digest = hashlib.sha256(
                (previous + canonical_json(body)).encode()
            ).hexdigest()
            if row["previous_hash"] != previous or row["event_hash"] != digest:
                return False
            previous = digest
        return True

    def recent_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [dict(r) | {"details": json.loads(r["details_json"])} for r in rows]

    def add_document(self, title: str, body: str, source: str = "manual") -> str:
        doc_id = (
            "doc_"
            + hashlib.sha256((source + "\\0" + title).encode("utf-8")).hexdigest()[:16]
        )
        with self.connect() as db:
            db.execute(
                "INSERT INTO context_documents VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET "
                "title=excluded.title,body=excluded.body,source=excluded.source,updated_at=excluded.updated_at",
                (doc_id, title, body, source, utcnow()),
            )
        return doc_id

    def get_document(self, document_id: str, offset: int = 0, limit: int = 12000) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT document_id,title,source,updated_at,length(body) AS total_chars,"
                "substr(body,?,?) AS body FROM context_documents WHERE document_id=?",
                (offset + 1, limit, document_id),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["offset"] = offset
        end = offset + len(result["body"])
        result["next_offset"] = end if end < result["total_chars"] else None
        return result

    def save_workflow(
        self,
        client_id: str,
        user_identity: str,
        workflow_id: str,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        """Create or revision-checkpoint a workflow in the caller's namespace.

        The caller supplies the revision it last read (zero for a new workflow).
        A compare-and-swap update prevents concurrent continuations from silently
        overwriting each other's state. Workflow bodies are deliberately bounded.
        """
        if not all(isinstance(v, str) and v and len(v) <= 256 for v in
                   (client_id, user_identity, workflow_id)):
            raise ValueError("workflow identity fields must be non-empty strings of at most 256 characters")
        if not isinstance(record, dict) or not isinstance(record.get("revision"), int):
            raise ValueError("workflow record must include an integer revision")
        allowed_fields = {
            "objective", "status", "completed", "pending", "next_action",
            "references", "artifact_refs", "task_ids", "dependencies",
            "repositories", "acceptance", "evidence", "blockers", "revision",
        }
        if set(record) - allowed_fields:
            raise ValueError("workflow record contains unsupported fields")
        if record.get("status") not in {
            "planned", "running", "approval_required", "blocked", "completed",
            "failed", "rejected", "expired", "cancelled",
        }:
            raise ValueError("workflow status is invalid")
        for key, value in record.items():
            if key == "revision":
                continue
            if key == "status":
                continue
            if isinstance(value, str):
                if len(value) > 2000:
                    raise ValueError("workflow field exceeds the 2 KB limit")
            elif isinstance(value, list):
                if len(value) > 50 or any(not isinstance(item, str) or len(item) > 1000 for item in value):
                    raise ValueError("workflow list fields accept at most 50 strings of 1 KB each")
            else:
                raise ValueError("workflow fields must be strings, string lists, status, or revision")
        if record["revision"] < 0:
            raise ValueError("workflow revision cannot be negative")
        body = canonical_json(record)
        if len(body.encode("utf-8")) > 64_000:
            raise ValueError("workflow checkpoint exceeds the 64 KB limit")

        namespace = hashlib.sha256(
            (client_id + "\0" + user_identity + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        document_id = "workflow_" + namespace
        source = "workflow:" + client_id
        now = utcnow()
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body FROM context_documents WHERE document_id=?", (document_id,)
            ).fetchone()
            if row is None:
                if record["revision"] != 0:
                    db.rollback()
                    raise ValueError("workflow revision conflict")
                next_revision = 1
                title = "Workflow " + workflow_id
                saved = {**record, "revision": next_revision}
                db.execute(
                    "INSERT INTO context_documents VALUES(?,?,?,?,?)",
                    (document_id, title, canonical_json(saved), source, now),
                )
            else:
                current = json.loads(row["body"])
                if current.get("revision") != record["revision"]:
                    db.rollback()
                    raise ValueError("workflow revision conflict")
                next_revision = record["revision"] + 1
                saved = {**record, "revision": next_revision}
                db.execute(
                    "UPDATE context_documents SET body=?,updated_at=? WHERE document_id=?",
                    (canonical_json(saved), now, document_id),
                )
            db.commit()
        return {
            "document_id": document_id,
            "workflow_id": workflow_id,
            "revision": next_revision,
            "updated_at": now,
        }

    def get_workflow(
        self, client_id: str, user_identity: str, workflow_id: str
    ) -> dict[str, Any] | None:
        if not all(isinstance(v, str) and v and len(v) <= 256 for v in
                   (client_id, user_identity, workflow_id)):
            raise ValueError("workflow identity fields must be non-empty strings of at most 256 characters")
        namespace = hashlib.sha256(
            (client_id + "\0" + user_identity + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        with self.connect() as db:
            row = db.execute(
                "SELECT document_id,body,updated_at FROM context_documents WHERE document_id=? AND source=?",
                ("workflow_" + namespace, "workflow:" + client_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "document_id": row["document_id"],
            "workflow_id": workflow_id,
            "record": json.loads(row["body"]),
            "updated_at": row["updated_at"],
        }

    def query_context(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        import re
        stop = {"the","and","for","with","from","this","that","what","how","can","you","your","my","please","is","of","to","in","a","an","it","on","our","do"}
        terms = list(dict.fromkeys(t for t in re.findall(r"[\w-]+",query.lower()) if len(t)>1 and t not in stop))[:24]
        if not terms:
            return []
        # Rank title hits and distinct matching terms before recency. instr treats
        # wildcard characters literally rather than turning them into SQL patterns.
        scores = " + ".join(["(CASE WHEN instr(lower(title),?)>0 THEN 4 ELSE 0 END + CASE WHEN instr(lower(body),?)>0 THEN 1 ELSE 0 END)" for _ in terms])
        params = [t for t in terms for _ in range(2)]
        with self.connect() as db:
            rows = db.execute(
                f"""SELECT document_id,title,substr(body,1,600) AS snippet,source,updated_at,
                    ({scores}) AS relevance FROM context_documents
                    WHERE source NOT LIKE 'workflow:%' AND relevance>0
                    ORDER BY relevance DESC,updated_at DESC,document_id LIMIT ?""",
                (*params,max(1,min(limit,6))),
            ).fetchall()
        return [{k:r[k] for k in ("document_id","title","snippet","source","updated_at")} for r in rows]



_store: SQLiteStore | None = None
_store_path: str | None = None


def get_store() -> SQLiteStore:
    global _store, _store_path
    path = os.environ.get("PAI_DB_PATH")
    if _store is None or path != _store_path:
        _store = SQLiteStore(path)
        _store_path = path
    return _store
