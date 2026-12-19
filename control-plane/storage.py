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
from control_plane.config import default_task_timeout_seconds, task_lease_seconds
from control_plane.execution_placement import is_control_plane_node, is_control_plane_node_id

ZERO_HASH = "0" * 64
MAX_TASK_LOG_BYTES = 262_144
LIFECYCLE_STATE_MAP = {
    "queued": "QUEUED",
    "approval_required": "WAITING_FOR_APPROVAL",
    "owner_action_required": "WAITING_FOR_APPROVAL",
    "waiting_for_worker": "WAITING_FOR_WORKER",
    "running": "RUNNING",
    "cancelling": "CANCELLING",
    "cancelled": "CANCELLED",
    "completed": "SUCCEEDED",
    "failed": "FAILED",
    "timed_out": "TIMED_OUT",
    "interrupted": "INTERRUPTED",
    "expired": "EXPIRED",
    "rejected": "REJECTED",
}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_owner_identity(user_identity: str | None) -> str:
    """Map aliases of the configured platform owner to a single canonical owner."""
    raw = (user_identity or "").strip()
    oauth_owner = os.environ.get("PAI_OAUTH_OWNER_ID", "").strip()
    owner_aliases = {"owner", "hermes-owner"}
    if oauth_owner:
        owner_aliases.add(oauth_owner)
    if not raw or raw in owner_aliases:
        return "owner"
    return raw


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
            CREATE TABLE IF NOT EXISTS device_access_policies (
              device_id TEXT PRIMARY KEY, source TEXT NOT NULL, hostname TEXT NOT NULL,
              dns_name TEXT NOT NULL DEFAULT '', os TEXT NOT NULL DEFAULT 'unknown',
              tailscale_ips_json TEXT NOT NULL DEFAULT '[]', target_name TEXT, host TEXT, port INTEGER,
              online INTEGER NOT NULL DEFAULT 0, last_seen TEXT, is_self INTEGER NOT NULL DEFAULT 0,
              access_level TEXT NOT NULL DEFAULT 'blocked', device_role TEXT NOT NULL DEFAULT 'unassigned',
              execution_enabled INTEGER NOT NULL DEFAULT 0, privilege_profile TEXT NOT NULL DEFAULT 'none',
              updated_at TEXT NOT NULL, updated_by TEXT NOT NULL DEFAULT 'system'
            );
            CREATE INDEX IF NOT EXISTS idx_device_policy_target ON device_access_policies(target_name);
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
            CREATE INDEX IF NOT EXISTS idx_tasks_client_updated ON tasks(client_id, user_identity, updated_at DESC, task_id DESC);
            CREATE TABLE IF NOT EXISTS audit_events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
              timestamp TEXT NOT NULL, client_id TEXT NOT NULL, user_identity TEXT NOT NULL,
              target_node TEXT NOT NULL, operation TEXT NOT NULL, target_resource TEXT NOT NULL,
              approval_status TEXT NOT NULL, result TEXT NOT NULL, client_ip TEXT,
              details_json TEXT NOT NULL, previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS context_documents (
              document_id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
              source TEXT NOT NULL, updated_at TEXT NOT NULL,
              owner_identity TEXT NOT NULL DEFAULT 'owner',
              origin_client_id TEXT NOT NULL DEFAULT '',
              visibility TEXT NOT NULL DEFAULT 'owner_shared',
              project TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS task_logs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              task_id TEXT NOT NULL,
              stream TEXT NOT NULL,
              seq INTEGER NOT NULL,
              chunk TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_task_logs_task ON task_logs(task_id, seq);
            CREATE TABLE IF NOT EXISTS chatgpt_import_jobs (
              job_id TEXT PRIMARY KEY,
              owner_identity TEXT NOT NULL,
              client_id TEXT NOT NULL,
              archive_sha256 TEXT NOT NULL,
              visibility TEXT NOT NULL,
              project TEXT NOT NULL DEFAULT '',
              status TEXT NOT NULL,
              total_conversations INTEGER NOT NULL DEFAULT 0,
              processed_conversations INTEGER NOT NULL DEFAULT 0,
              imported_count INTEGER NOT NULL DEFAULT 0,
              deduplicated_count INTEGER NOT NULL DEFAULT 0,
              skipped_count INTEGER NOT NULL DEFAULT 0,
              last_cursor TEXT NOT NULL DEFAULT '',
              error TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chatgpt_archive_entries (
              entry_id TEXT PRIMARY KEY,
              owner_identity TEXT NOT NULL,
              archive_sha256 TEXT NOT NULL,
              conversation_id TEXT NOT NULL,
              content_sha256 TEXT NOT NULL,
              title TEXT NOT NULL,
              created_at_iso TEXT NOT NULL,
              updated_at_iso TEXT NOT NULL,
              attachment_refs_json TEXT NOT NULL DEFAULT '[]',
              nonce BLOB NOT NULL,
              ciphertext BLOB NOT NULL,
              document_id TEXT NOT NULL,
              visibility TEXT NOT NULL,
              project TEXT NOT NULL DEFAULT '',
              imported_at TEXT NOT NULL,
              UNIQUE(owner_identity, conversation_id)
            );
            CREATE INDEX IF NOT EXISTS idx_chatgpt_archive_owner ON chatgpt_archive_entries(owner_identity, archive_sha256);
            CREATE TABLE IF NOT EXISTS cloud_providers (
              provider TEXT PRIMARY KEY,
              display_name TEXT NOT NULL,
              auth_state TEXT NOT NULL,
              account_id TEXT,
              account_name TEXT,
              capabilities_json TEXT NOT NULL DEFAULT '[]',
              missing_permissions_json TEXT NOT NULL DEFAULT '[]',
              quotas_json TEXT NOT NULL DEFAULT '{}',
              expenditure_json TEXT NOT NULL DEFAULT '{}',
              config_json TEXT NOT NULL DEFAULT '{}',
              error TEXT,
              last_synced_at TEXT,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cloud_resources (
              resource_id TEXT PRIMARY KEY,
              provider TEXT NOT NULL,
              resource_type TEXT NOT NULL,
              name TEXT NOT NULL,
              region TEXT NOT NULL DEFAULT 'unknown',
              health TEXT NOT NULL DEFAULT 'unknown',
              metadata_json TEXT NOT NULL DEFAULT '{}',
              synced_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_resources_provider ON cloud_resources(provider, resource_type);
            CREATE TABLE IF NOT EXISTS browser_sessions (
              session_id TEXT PRIMARY KEY,
              node_id TEXT NOT NULL,
              browser TEXT NOT NULL,
              profile_label TEXT NOT NULL DEFAULT 'owner',
              permissions_json TEXT NOT NULL DEFAULT '[]',
              authorized_tabs_json TEXT NOT NULL DEFAULT '[]',
              status TEXT NOT NULL DEFAULT 'active',
              created_at TEXT NOT NULL,
              expires_at TEXT NOT NULL,
              last_heartbeat_at TEXT NOT NULL,
              revoked_at TEXT
            );
            CREATE TABLE IF NOT EXISTS workflow_schedules (
              schedule_id TEXT PRIMARY KEY,
              client_id TEXT NOT NULL,
              user_identity TEXT NOT NULL,
              target_node TEXT NOT NULL,
              operation TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              interval_seconds INTEGER NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              last_run_at TEXT,
              next_run_at TEXT NOT NULL,
              last_task_id TEXT,
              last_status TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            """)
            # Owner-designated Pi5 full execution; Oracle is permanently blocked.
            db.execute("""INSERT OR IGNORE INTO device_access_policies (device_id,source,hostname,access_level,device_role,execution_enabled,privilege_profile,updated_at,updated_by) VALUES('node:pi5','registered_node','raspberrypi','full','execution',1,'full',datetime('now'),'owner-migration')""")
            db.execute("""INSERT OR IGNORE INTO device_access_policies (device_id,source,hostname,access_level,device_role,execution_enabled,privilege_profile,is_self,updated_at,updated_by) VALUES('node:oracle','control_plane','oracle','blocked','control_plane',0,'none',1,datetime('now'),'owner-migration')""")
            for control_id in ("oci-hermes", "hermes-agent", "hermes-network-vnic"):
                db.execute("""INSERT OR IGNORE INTO device_access_policies
                    (device_id,source,hostname,access_level,device_role,execution_enabled,privilege_profile,is_self,updated_at,updated_by)
                    VALUES(?,'control_plane',?,'blocked','control_plane',0,'none',1,datetime('now'),'owner-migration')""",(f"node:{control_id}",control_id))
            db.execute("""INSERT OR IGNORE INTO device_access_policies
                (device_id,source,hostname,target_name,host,port,access_level,device_role,execution_enabled,privilege_profile,updated_at,updated_by)
                VALUES('remote:awarespan-training','manual','AWARESPAN training VM','awarespan-training','129.225.123.226',22,'blocked','project',0,'none',datetime('now'),'owner-migration')""")
            node_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(nodes)").fetchall()
            }
            for column, definition in [
                ("ephemeral", "INTEGER NOT NULL DEFAULT 0"),
                ("expires_at", "TEXT"),
                ("allowed_modes_json", "TEXT NOT NULL DEFAULT '[\"AUTOMATIC\",\"BROWSER_ONLY\",\"FULL_DESKTOP\"]'"),
            ]:
                if column not in node_columns:
                    try:
                        db.execute(f"ALTER TABLE nodes ADD COLUMN {column} {definition}")
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            raise
            task_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(tasks)").fetchall()
            }
            additive_columns = [
                ("trusted_execution", "INTEGER NOT NULL DEFAULT 0"),
                ("approval_reason", "TEXT NOT NULL DEFAULT ''"),
                ("approval_consequences", "TEXT NOT NULL DEFAULT ''"),
                ("timeout_seconds", "INTEGER NOT NULL DEFAULT 300"),
                ("idempotency_key", "TEXT"),
                ("idempotent", "INTEGER NOT NULL DEFAULT 0"),
                ("attempt", "INTEGER NOT NULL DEFAULT 1"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 1"),
                ("retry_backoff_seconds", "INTEGER NOT NULL DEFAULT 5"),
                ("next_attempt_at", "TEXT"),
                ("progress_percent", "INTEGER"),
                ("progress_message", "TEXT NOT NULL DEFAULT ''"),
                ("stdout_tail", "TEXT NOT NULL DEFAULT ''"),
                ("stderr_tail", "TEXT NOT NULL DEFAULT ''"),
                ("log_offset", "INTEGER NOT NULL DEFAULT 0"),
                ("lease_expires_at", "TEXT"),
                ("worker_heartbeat_at", "TEXT"),
                ("cancel_requested_at", "TEXT"),
                ("failure_reason", "TEXT"),
                ("exit_code", "INTEGER"),
                ("approval_digest", "TEXT NOT NULL DEFAULT ''"),
                ("approval_expires_at", "TEXT"),
            ]
            for column, definition in additive_columns:
                if column not in task_columns:
                    try:
                        db.execute(f"ALTER TABLE tasks ADD COLUMN {column} {definition}")
                    except sqlite3.OperationalError as exc:
                        # Another service process may complete this additive migration
                        # at the same time. Accept only that exact benign race.
                        if "duplicate column name" not in str(exc).lower():
                            raise
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_idempotency "
                "ON tasks(client_id, idempotency_key) WHERE idempotency_key IS NOT NULL"
            )
            doc_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(context_documents)").fetchall()
            }
            for column, definition in [
                ("owner_identity", "TEXT NOT NULL DEFAULT 'owner'"),
                ("origin_client_id", "TEXT NOT NULL DEFAULT ''"),
                ("visibility", "TEXT NOT NULL DEFAULT 'owner_shared'"),
                ("project", "TEXT NOT NULL DEFAULT ''"),
            ]:
                if column not in doc_columns:
                    try:
                        db.execute(f"ALTER TABLE context_documents ADD COLUMN {column} {definition}")
                    except sqlite3.OperationalError as exc:
                        if "duplicate column name" not in str(exc).lower():
                            raise
            # Backfill legacy rows preserving provenance and keeping existing workflows private.
            db.execute(
                """UPDATE context_documents
                   SET origin_client_id = substr(source, 10),
                       visibility = 'client_private',
                       owner_identity = 'owner'
                   WHERE document_id LIKE 'workflow_%'
                     AND source LIKE 'workflow:%'
                     AND origin_client_id = ''"""
            )
            db.execute(
                """UPDATE context_documents
                   SET origin_client_id = CASE
                         WHEN instr(substr(source, 16), ':') > 0
                           THEN substr(source, 16, instr(substr(source, 16), ':') - 1)
                         ELSE ''
                       END,
                       owner_identity = 'owner',
                       visibility = CASE
                         WHEN source LIKE 'external-brain:%:conversation:%' THEN 'client_private'
                         ELSE 'owner_shared'
                       END
                   WHERE source LIKE 'external-brain:%'
                     AND origin_client_id = ''"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_context_owner_vis ON context_documents(owner_identity, visibility)"
            )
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
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        token_hash = self.token_hash(node_token) if node_token else None
        ephemeral = bool(data.get("ephemeral", False))
        expires_at = data.get("expires_at")
        if ephemeral and not expires_at:
            ttl = max(300, min(int(data.get("ttl_seconds") or 3600), 86400))
            expires_at = (now_dt + timedelta(seconds=ttl)).isoformat()
        elif not ephemeral:
            expires_at = None
        allowed_modes = data.get("allowed_modes") or ["AUTOMATIC", "BROWSER_ONLY", "FULL_DESKTOP"]
        with self.connect() as db:
            db.execute(
                """INSERT INTO nodes(node_id,hostname,architecture,ram_mb,tier,capabilities_json,
                   tailscale_ip,node_token_hash,registered_at,last_seen,metadata_json,
                   ephemeral,expires_at,allowed_modes_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(node_id) DO UPDATE SET hostname=excluded.hostname,
                   architecture=excluded.architecture,ram_mb=excluded.ram_mb,tier=excluded.tier,
                   capabilities_json=excluded.capabilities_json,tailscale_ip=excluded.tailscale_ip,
                   node_token_hash=COALESCE(excluded.node_token_hash,nodes.node_token_hash),
                   last_seen=excluded.last_seen,metadata_json=excluded.metadata_json,
                   ephemeral=excluded.ephemeral,expires_at=excluded.expires_at,
                   allowed_modes_json=excluded.allowed_modes_json""",
                (
                    data["node_id"],
                    data.get("hostname", data["node_id"]),
                    data.get("architecture", "unknown"),
                    int(data.get("ram_mb", 0)),
                    data.get("tier", "temporary_worker" if ephemeral else "worker"),
                    canonical_json(data.get("capabilities", [])),
                    data.get("tailscale_ip"),
                    token_hash,
                    now,
                    now,
                    canonical_json(data.get("metadata", {})),
                    int(ephemeral),
                    expires_at,
                    canonical_json(allowed_modes),
                ),
            )
            db.execute("""INSERT OR IGNORE INTO device_access_policies
                (device_id,source,hostname,access_level,device_role,execution_enabled,privilege_profile,updated_at,updated_by)
                VALUES(?,?,?,'blocked','unassigned',0,'none',?,'system-registration')""",
                (f"node:{data['node_id']}","registered_node",data.get("hostname",data["node_id"]),now))

    def upsert_device_inventory(self, device: dict[str, Any]) -> None:
        from control_plane.device_access import validate_device_policy
        did,ips=str(device["device_id"]),device.get("tailscale_ips") or []; self_device=bool(device.get("is_self"))
        with self.connect() as db:
            old=db.execute("SELECT * FROM device_access_policies WHERE device_id=?",(did,)).fetchone()
            matched=None
            if ips:
                q=",".join("?" for _ in ips); matched=db.execute(f"SELECT node_id FROM nodes WHERE tailscale_ip IN ({q}) LIMIT 1",tuple(ips)).fetchone()
            legacy=db.execute("SELECT * FROM device_access_policies WHERE device_id=?",(f"node:{matched['node_id']}",)).fetchone() if matched else None
            prior=old or legacy
            pol=({"access_level":"blocked","device_role":"control_plane","execution_enabled":False,"privilege_profile":"none"} if self_device else
                 {"access_level":prior["access_level"],"device_role":prior["device_role"],"execution_enabled":bool(prior["execution_enabled"]),"privilege_profile":prior["privilege_profile"]} if prior else
                 {"access_level":"blocked","device_role":"unassigned","execution_enabled":False,"privilege_profile":"none"})
            pol=validate_device_policy(pol,is_control_plane=self_device)
            db.execute("""INSERT INTO device_access_policies (device_id,source,hostname,dns_name,os,tailscale_ips_json,online,last_seen,is_self,access_level,device_role,execution_enabled,privilege_profile,updated_at,updated_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET source=excluded.source,hostname=excluded.hostname,dns_name=excluded.dns_name,os=excluded.os,tailscale_ips_json=excluded.tailscale_ips_json,online=excluded.online,last_seen=excluded.last_seen,is_self=excluded.is_self,access_level=CASE WHEN device_access_policies.is_self=1 THEN 'blocked' ELSE device_access_policies.access_level END,device_role=CASE WHEN device_access_policies.is_self=1 THEN 'control_plane' ELSE device_access_policies.device_role END,execution_enabled=CASE WHEN device_access_policies.is_self=1 THEN 0 ELSE device_access_policies.execution_enabled END,privilege_profile=CASE WHEN device_access_policies.is_self=1 THEN 'none' ELSE device_access_policies.privilege_profile END""",
                (did,"tailscale",device.get("hostname","unknown"),device.get("dns_name",""),device.get("os","unknown"),canonical_json(ips),int(bool(device.get("online"))),device.get("last_seen"),int(self_device),pol["access_level"],pol["device_role"],int(pol["execution_enabled"]),pol["privilege_profile"],utcnow(),"system"))

    def upsert_manual_device(self,target_name:str,hostname:str,host:str,port:int=22)->str:
        did="remote:"+target_name
        with self.connect() as db:
            db.execute("""INSERT INTO device_access_policies (device_id,source,hostname,target_name,host,port,access_level,device_role,execution_enabled,privilege_profile,updated_at,updated_by) VALUES(?,'manual',?,?,?,?,'blocked','unassigned',0,'none',?,'owner') ON CONFLICT(device_id) DO UPDATE SET hostname=excluded.hostname,host=excluded.host,port=excluded.port""",(did,hostname,target_name,host,port,utcnow()))
        return did

    def set_device_policy(self,device_id:str,policy:dict[str,Any],updated_by:str)->dict[str,Any]|None:
        from control_plane.device_access import validate_device_policy
        with self.connect() as db:
            row=db.execute("SELECT * FROM device_access_policies WHERE device_id=?",(device_id,)).fetchone()
            if not row:return None
            clean=validate_device_policy(policy,is_control_plane=bool(row["is_self"]) or row["device_role"]=="control_plane")
            db.execute("UPDATE device_access_policies SET access_level=?,device_role=?,execution_enabled=?,privilege_profile=?,updated_at=?,updated_by=? WHERE device_id=?",(clean["access_level"],clean["device_role"],int(clean["execution_enabled"]),clean["privilege_profile"],utcnow(),updated_by,device_id))
            if row["source"] == "tailscale":
                ips=json.loads(row["tailscale_ips_json"])
                if ips:
                    marks=",".join("?" for _ in ips)
                    nodes=db.execute(f"SELECT node_id FROM nodes WHERE tailscale_ip IN ({marks})",tuple(ips)).fetchall()
                    for node in nodes:
                        db.execute("UPDATE device_access_policies SET access_level=?,device_role=?,execution_enabled=?,privilege_profile=?,updated_at=?,updated_by=? WHERE device_id=?",
                            (clean["access_level"],clean["device_role"],int(clean["execution_enabled"]),clean["privilege_profile"],utcnow(),updated_by,f"node:{node['node_id']}"))
            elif row["source"] == "registered_node":
                node=db.execute("SELECT tailscale_ip FROM nodes WHERE node_id=?",(device_id.removeprefix("node:"),)).fetchone()
                if node and node["tailscale_ip"]:
                    for peer in db.execute("SELECT device_id,tailscale_ips_json FROM device_access_policies WHERE source='tailscale'").fetchall():
                        if node["tailscale_ip"] in json.loads(peer["tailscale_ips_json"]):
                            db.execute("UPDATE device_access_policies SET access_level=?,device_role=?,execution_enabled=?,privilege_profile=?,updated_at=?,updated_by=? WHERE device_id=?",
                                (clean["access_level"],clean["device_role"],int(clean["execution_enabled"]),clean["privilege_profile"],utcnow(),updated_by,peer["device_id"]))
        return self.get_device_policy(device_id)

    def get_device_policy(self,device_id:str)->dict[str,Any]|None:
        with self.connect() as db: row=db.execute("SELECT * FROM device_access_policies WHERE device_id=?",(device_id,)).fetchone()
        if not row:return None
        out=dict(row);out["tailscale_ips"]=json.loads(out.pop("tailscale_ips_json"))
        for k in ("online","is_self","execution_enabled"):out[k]=bool(out[k])
        return out

    def list_device_policies(self)->list[dict[str,Any]]:
        with self.connect() as db: rows=db.execute("SELECT device_id FROM device_access_policies ORDER BY source,hostname,device_id").fetchall()
        return [p for r in rows if (p:=self.get_device_policy(r["device_id"])) is not None]

    def get_node_access_policy(self,node_id:str)->dict[str,Any]|None:
        node=self.get_node(node_id)
        direct=self.get_device_policy(f"node:{node_id}")
        policy=direct
        if policy is None and node and node.get("tailscale_ip"):
            policy=next((p for p in self.list_device_policies() if node["tailscale_ip"] in p.get("tailscale_ips",[])),None)
        if policy is not None and policy.get("access_level")=="restricted":
            metadata=(node or {}).get("metadata") or {}
            policy["restricted_executor_ready"]=metadata.get("restricted_executor_ready") is True
        return policy

    def get_remote_access_policy(self,target_name:str)->dict[str,Any]|None:
        return next((p for p in self.list_device_policies() if p.get("target_name")==target_name),None)

    def verify_node_token(self, node_id: str, token: str) -> bool:
        now = utcnow()
        with self.connect() as db:
            row = db.execute(
                "SELECT node_token_hash, expires_at FROM nodes WHERE node_id=?", (node_id,)
            ).fetchone()
            if not row or not row["node_token_hash"]:
                return False
            if row["expires_at"] and row["expires_at"] <= now:
                db.execute("UPDATE nodes SET node_token_hash=NULL WHERE node_id=?", (node_id,))
                return False
        return bool(secrets.compare_digest(row["node_token_hash"], self.token_hash(token)))

    def revoke_node(self, node_id: str) -> bool:
        with self.connect() as db:
            cur = db.execute(
                "UPDATE nodes SET node_token_hash=NULL,last_seen=NULL WHERE node_id=?",
                (node_id,),
            )
            return cur.rowcount > 0

    def heartbeat(self, node_id: str, metadata: dict[str, Any] | None = None) -> bool:
        now = utcnow()
        with self.connect() as db:
            cur = db.execute(
                """UPDATE nodes SET last_seen=?,metadata_json=?,tailscale_ip=COALESCE(?,tailscale_ip)
                   WHERE node_id=? AND (expires_at IS NULL OR expires_at > ?)""",
                (
                    now,
                    canonical_json(metadata or {}),
                    (metadata or {}).get("tailscale_ip"),
                    node_id,
                    now,
                ),
            )
            return cur.rowcount > 0

    def list_nodes(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM nodes ORDER BY node_id").fetchall()
        now_dt = datetime.now(timezone.utc)
        now = now_dt.timestamp()
        now_iso = now_dt.isoformat()
        out = []
        for row in rows:
            last = row["last_seen"]
            expires_at = row["expires_at"] if "expires_at" in row.keys() else None
            ephemeral = bool(row["ephemeral"]) if "ephemeral" in row.keys() else False
            expired = bool(expires_at and expires_at <= now_iso)
            try:
                age = now - datetime.fromisoformat(last).timestamp() if last else None
            except ValueError:
                age = None
            raw_modes = row["allowed_modes_json"] if "allowed_modes_json" in row.keys() else '["AUTOMATIC","BROWSER_ONLY","FULL_DESKTOP"]'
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
                    "ephemeral": ephemeral,
                    "expires_at": expires_at,
                    "expired": expired,
                    "allowed_modes": json.loads(raw_modes),
                    "status": "offline" if expired else ("online" if age is not None and age <= 120 else "offline"),
                    "metadata": json.loads(row["metadata_json"]),
                }
            )
        return out

    def register_browser_session(
        self,
        *,
        session_id: str,
        node_id: str,
        browser: str,
        profile_label: str,
        permissions: list[str],
        authorized_tabs: list[dict[str, Any]],
        ttl_seconds: int = 3600,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        bounded_ttl = max(60, min(int(ttl_seconds), 28800))
        expires_at = (now_dt + timedelta(seconds=bounded_ttl)).isoformat()
        with self._lock, self.connect() as db:
            db.execute(
                """INSERT INTO browser_sessions(
                     session_id,node_id,browser,profile_label,permissions_json,
                     authorized_tabs_json,status,created_at,expires_at,last_heartbeat_at,revoked_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,NULL)
                   ON CONFLICT(session_id) DO UPDATE SET
                     permissions_json=excluded.permissions_json,
                     authorized_tabs_json=excluded.authorized_tabs_json,
                     status='active',expires_at=excluded.expires_at,
                     last_heartbeat_at=excluded.last_heartbeat_at,revoked_at=NULL""",
                (
                    session_id,
                    node_id,
                    browser,
                    profile_label,
                    canonical_json(permissions),
                    canonical_json(authorized_tabs),
                    "active",
                    now,
                    expires_at,
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        return self._browser_session_dict(row)

    @staticmethod
    def _browser_session_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["permissions"] = json.loads(d.pop("permissions_json"))
        d["authorized_tabs"] = json.loads(d.pop("authorized_tabs_json"))
        return d

    def list_browser_sessions(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        now = utcnow()
        with self._lock, self.connect() as db:
            db.execute(
                "UPDATE browser_sessions SET status='expired' WHERE status='active' AND expires_at<=?",
                (now,),
            )
            query = (
                "SELECT * FROM browser_sessions ORDER BY created_at DESC"
                if include_inactive
                else "SELECT * FROM browser_sessions WHERE status='active' ORDER BY created_at DESC"
            )
            rows = db.execute(query).fetchall()
        return [self._browser_session_dict(r) for r in rows]

    def revoke_browser_session(self, session_id: str) -> dict[str, Any] | None:
        now = utcnow()
        with self._lock, self.connect() as db:
            cur = db.execute(
                "UPDATE browser_sessions SET status='revoked',revoked_at=? WHERE session_id=? AND status='active'",
                (now, session_id),
            )
            if cur.rowcount == 0:
                row = db.execute(
                    "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
                ).fetchone()
                return self._browser_session_dict(row) if row else None
            row = db.execute(
                "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        return self._browser_session_dict(row) if row else None

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        return next((n for n in self.list_nodes() if n["node_id"] == node_id), None)

    def create_task(self, task: dict[str, Any]) -> None:
        now = utcnow()
        payload = task.get("payload", {})
        timeout_seconds = int(
            task.get("timeout_seconds")
            or (payload.get("timeout") if isinstance(payload, dict) else None)
            or default_task_timeout_seconds()
        )
        initial_status = task.get("initial_status") or (
            "approval_required" if task.get("requires_approval") else "queued"
        )
        with self.connect() as db:
            db.execute(
                """INSERT INTO tasks(task_id,target_node,operation,payload_json,required_scope,client_id,
                   user_identity,status,requires_approval,approved,created_at,updated_at,trusted_execution,
                   approval_reason,approval_consequences,timeout_seconds,idempotency_key,idempotent,
                   attempt,max_attempts,retry_backoff_seconds)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task["task_id"],
                    task["target_node"],
                    task["operation"],
                    canonical_json(payload),
                    task["required_scope"],
                    task["client_id"],
                    task["user_identity"],
                    initial_status,
                    int(task.get("requires_approval", False)),
                    int(task.get("approved", False)),
                    now,
                    now,
                    int(task.get("trusted_execution", False)),
                    str(task.get("approval_reason", ""))[:500],
                    str(task.get("approval_consequences", ""))[:500],
                    timeout_seconds,
                    task.get("idempotency_key"),
                    int(bool(task.get("idempotent", False))),
                    int(task.get("attempt", 1)),
                    max(1, int(task.get("max_attempts", 1))),
                    max(1, int(task.get("retry_backoff_seconds", 5))),
                ),
            )

    def create_or_reuse_task(self, task: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Atomically create a task or return an existing one for the same idempotency key."""
        idempotency_key = task.get("idempotency_key")
        if not idempotency_key:
            self.create_task(task)
            created = self.get_task(task["task_id"])
            assert created is not None
            return created, False
        payload_json = canonical_json(task.get("payload", {}))
        now = utcnow()
        payload = task.get("payload", {})
        timeout_seconds = int(
            task.get("timeout_seconds")
            or (payload.get("timeout") if isinstance(payload, dict) else None)
            or default_task_timeout_seconds()
        )
        initial_status = task.get("initial_status") or (
            "approval_required" if task.get("requires_approval") else "queued"
        )
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM tasks WHERE client_id=? AND idempotency_key=?",
                (task["client_id"], idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["target_node"] != task["target_node"]
                    or existing["operation"] != task["operation"]
                    or existing["payload_json"] != payload_json
                ):
                    db.rollback()
                    raise ValueError("Idempotency key already used with different task parameters")
                db.commit()
                return self._task_dict(existing), True
            db.execute(
                """INSERT INTO tasks(task_id,target_node,operation,payload_json,required_scope,client_id,
                   user_identity,status,requires_approval,approved,created_at,updated_at,trusted_execution,
                   approval_reason,approval_consequences,timeout_seconds,idempotency_key,idempotent,
                   attempt,max_attempts,retry_backoff_seconds)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task["task_id"],
                    task["target_node"],
                    task["operation"],
                    payload_json,
                    task["required_scope"],
                    task["client_id"],
                    task["user_identity"],
                    initial_status,
                    int(task.get("requires_approval", False)),
                    int(task.get("approved", False)),
                    now,
                    now,
                    int(task.get("trusted_execution", False)),
                    str(task.get("approval_reason", ""))[:500],
                    str(task.get("approval_consequences", ""))[:500],
                    timeout_seconds,
                    idempotency_key,
                    int(bool(task.get("idempotent", False))),
                    int(task.get("attempt", 1)),
                    max(1, int(task.get("max_attempts", 1))),
                    max(1, int(task.get("retry_backoff_seconds", 5))),
                ),
            )
            created_row = db.execute(
                "SELECT * FROM tasks WHERE task_id=?", (task["task_id"],)
            ).fetchone()
            db.commit()
            return self._task_dict(created_row), False

    def list_tasks(
        self,
        *,
        client_id: str | None = None,
        status: str | None = None,
        target_node: str | None = None,
        operation: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if client_id:
            clauses.append("client_id=?")
            params.append(client_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if target_node:
            clauses.append("target_node=?")
            params.append(target_node)
        if operation:
            clauses.append("operation=?")
            params.append(operation)
        if since:
            clauses.append("created_at>=?")
            params.append(since)
        if until:
            clauses.append("created_at<=?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        bounded_limit = max(1, min(int(limit), 200))
        bounded_offset = max(0, int(offset))
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at DESC, task_id DESC LIMIT ? OFFSET ?",
                (*params, bounded_limit, bounded_offset),
            ).fetchall()
        return [self._task_dict(row) for row in rows]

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
        d["idempotent"] = bool(d.get("idempotent", False))
        d["lifecycle_state"] = LIFECYCLE_STATE_MAP.get(d.get("status", ""), "UNKNOWN")
        return d

    def approve_task(
        self,
        task_id: str,
        expires_after: str | None = None,
        *,
        approval_ttl_seconds: int = 900,
    ) -> bool:
        from control_plane.worker_admin import task_approval_digest

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        approval_expires_at = (now_dt + timedelta(seconds=max(1, int(approval_ttl_seconds)))).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM tasks WHERE task_id=? AND status='approval_required' AND (? IS NULL OR created_at>?)",
                (task_id, expires_after, expires_after),
            ).fetchone()
            if row is None:
                db.commit()
                return False
            task = self._task_dict(row)
            digest = task_approval_digest(task)
            cur = db.execute(
                "UPDATE tasks SET approved=1,status='queued',approval_digest=?,approval_expires_at=?,updated_at=? "
                "WHERE task_id=? AND status='approval_required' AND (? IS NULL OR created_at>?)",
                (digest, approval_expires_at, now, task_id, expires_after, expires_after),
            )
            db.commit()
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

    def cancel_task(self, task_id: str) -> str | None:
        """Cancel queued/pending tasks immediately or signal running worker tasks to stop.

        Oracle maintenance tasks running in the executor cannot be safely
        aborted mid-rollback via this route.
        """
        now = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, operation FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is None:
                db.commit()
                return None
            if row["status"] in ("approval_required", "queued", "waiting_for_worker", "owner_action_required"):
                cur = db.execute(
                    "UPDATE tasks SET status='cancelled',error='Cancelled by authorized owner before execution',updated_at=?,completed_at=? "
                    "WHERE task_id=? AND status IN ('approval_required','queued','waiting_for_worker','owner_action_required')",
                    (now, now, task_id),
                )
                db.commit()
                return "cancelled" if cur.rowcount > 0 else None
            if row["status"] == "running" and row["operation"] != "owner_maintenance":
                cur = db.execute(
                    "UPDATE tasks SET status='cancelling',cancel_requested_at=?,updated_at=? "
                    "WHERE task_id=? AND status='running'",
                    (now, now, task_id),
                )
                db.commit()
                return "cancelling" if cur.rowcount > 0 else None
            db.commit()
            return None

    def claim_next_task(self, node_id: str) -> dict[str, Any] | None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_seconds = task_lease_seconds()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            node = db.execute("SELECT node_id,hostname,tier,tailscale_ip FROM nodes WHERE node_id=?", (node_id,)).fetchone()
            if is_control_plane_node_id(node_id) or (node and is_control_plane_node(dict(node))):
                db.commit()
                return None
            # Promote any tasks waiting for this worker to come online.
            db.execute(
                "UPDATE tasks SET status='queued',updated_at=? "
                "WHERE target_node=? AND status='waiting_for_worker' AND (requires_approval=0 OR approved=1)",
                (now, node_id),
            )
            # Check active tasks whose worker heartbeat lease has expired.
            # Never auto-replay non-idempotent tasks: mark them interrupted.
            active_rows = db.execute(
                "SELECT task_id,status,claimed_at,lease_expires_at,idempotent,attempt,max_attempts,retry_backoff_seconds "
                "FROM tasks WHERE target_node=? AND operation<>'owner_maintenance' AND status IN ('running','cancelling')",
                (node_id,),
            ).fetchall()
            for active in active_rows:
                deadline_iso = active["lease_expires_at"]
                if not deadline_iso and active["claimed_at"]:
                    try:
                        claimed_dt = datetime.fromisoformat(active["claimed_at"])
                        if claimed_dt.tzinfo is None:
                            claimed_dt = claimed_dt.replace(tzinfo=timezone.utc)
                        deadline_iso = (claimed_dt + timedelta(minutes=5)).isoformat()
                    except ValueError:
                        deadline_iso = None
                if not deadline_iso or deadline_iso >= now:
                    continue
                if active["status"] == "cancelling":
                    db.execute(
                        "UPDATE tasks SET status='cancelled',error='Cancelled while worker lease expired',failure_reason='cancelled_lease_expired',updated_at=?,completed_at=? "
                        "WHERE task_id=? AND status='cancelling'",
                        (now, now, active["task_id"]),
                    )
                elif active["idempotent"] and active["attempt"] < active["max_attempts"]:
                    backoff = max(1, int(active["retry_backoff_seconds"] or 5)) * (2 ** max(0, int(active["attempt"]) - 1))
                    next_attempt_at = (now_dt + timedelta(seconds=backoff)).isoformat()
                    db.execute(
                        "UPDATE tasks SET status='queued',attempt=attempt+1,next_attempt_at=?,claimed_at=NULL,lease_expires_at=NULL,updated_at=? "
                        "WHERE task_id=? AND status='running'",
                        (next_attempt_at, now, active["task_id"]),
                    )
                else:
                    db.execute(
                        "UPDATE tasks SET status='interrupted',error='Worker lease expired before task completion; non-idempotent task was not automatically retried',failure_reason='worker_lease_expired',updated_at=?,completed_at=? "
                        "WHERE task_id=? AND status='running'",
                        (now, now, active["task_id"]),
                    )
            from control_plane.worker_admin import OPERATIONS as WORKER_ADMIN_OPERATIONS, task_approval_digest

            while True:
                row = db.execute(
                    "SELECT * FROM tasks WHERE target_node=? AND status='queued' AND operation<>'owner_maintenance' "
                    "AND (requires_approval=0 OR approved=1) AND (next_attempt_at IS NULL OR next_attempt_at<=?) "
                    "ORDER BY created_at LIMIT 1",
                    (node_id, now),
                ).fetchone()
                if not row:
                    db.commit()
                    return None
                if row["operation"] in WORKER_ADMIN_OPERATIONS:
                    task_obj = self._task_dict(row)
                    expected_digest = task_approval_digest(task_obj)
                    stored_digest = task_obj.get("approval_digest") or ""
                    expires_at = task_obj.get("approval_expires_at")
                    if not stored_digest or stored_digest != expected_digest:
                        db.execute(
                            "UPDATE tasks SET status='failed',error='Task payload or identity failed owner approval verification',failure_reason='approval_digest_mismatch',updated_at=?,completed_at=? WHERE task_id=?",
                            (now, now, row["task_id"]),
                        )
                        continue
                    if expires_at and expires_at <= now:
                        db.execute(
                            "UPDATE tasks SET status='expired',error='Approved privileged task expired before worker claim',failure_reason='approval_expired',updated_at=?,completed_at=? WHERE task_id=?",
                            (now, now, row["task_id"]),
                        )
                        continue
                break
            db.execute(
                "UPDATE tasks SET status='running',claimed_at=?,worker_heartbeat_at=?,lease_expires_at=?,updated_at=? WHERE task_id=?",
                (now, now, lease_expires, now, row["task_id"]),
            )
            db.commit()
            return self.get_task(row["task_id"])

    def update_task_progress(
        self,
        task_id: str,
        node_id: str,
        *,
        progress_percent: int | None = None,
        progress_message: str | None = None,
        logs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Renew worker lease, append bounded log chunks, and report cancel state."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=task_lease_seconds())).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id,target_node,status,stdout_tail,stderr_tail,log_offset,progress_percent,progress_message "
                "FROM tasks WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None or row["target_node"] != node_id or row["status"] not in ("running", "cancelling"):
                db.commit()
                return None
            stdout_tail = row["stdout_tail"] or ""
            stderr_tail = row["stderr_tail"] or ""
            log_offset = int(row["log_offset"] or 0)
            if logs:
                current_bytes_row = db.execute(
                    "SELECT COALESCE(SUM(length(chunk)), 0) AS total_bytes FROM task_logs WHERE task_id=?",
                    (task_id,),
                ).fetchone()
                total_bytes = int(current_bytes_row["total_bytes"]) if current_bytes_row else 0
                for entry in logs:
                    stream = "stderr" if entry.get("stream") == "stderr" else "stdout"
                    chunk = str(entry.get("chunk", ""))
                    if not chunk:
                        continue
                    if stream == "stdout":
                        stdout_tail = (stdout_tail + chunk)[-4096:]
                    else:
                        stderr_tail = (stderr_tail + chunk)[-4096:]
                    room = MAX_TASK_LOG_BYTES - total_bytes
                    if room > 0:
                        bounded_chunk = chunk[:room]
                        log_offset += 1
                        db.execute(
                            "INSERT INTO task_logs(task_id,stream,seq,chunk,created_at) VALUES(?,?,?,?,?)",
                            (task_id, stream, log_offset, bounded_chunk, now),
                        )
                        total_bytes += len(bounded_chunk)
            new_progress = row["progress_percent"] if progress_percent is None else max(0, min(100, int(progress_percent)))
            new_message = row["progress_message"] if progress_message is None else str(progress_message)[:500]
            db.execute(
                "UPDATE tasks SET worker_heartbeat_at=?,lease_expires_at=?,progress_percent=?,progress_message=?,stdout_tail=?,stderr_tail=?,log_offset=?,updated_at=? "
                "WHERE task_id=?",
                (now, lease_expires, new_progress, new_message, stdout_tail, stderr_tail, log_offset, now, task_id),
            )
            db.commit()
            return {
                "task_id": task_id,
                "status": row["status"],
                "cancel_requested": row["status"] == "cancelling",
                "lease_expires_at": lease_expires,
                "log_offset": log_offset,
            }

    def get_task_logs(self, task_id: str, after_seq: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 500))
        with self.connect() as db:
            rows = db.execute(
                "SELECT seq,stream,chunk,created_at FROM task_logs WHERE task_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
                (task_id, max(0, int(after_seq)), bounded_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def finish_task(
        self, task_id: str, result: dict[str, Any], error: str | None = None
    ) -> bool:
        now = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, stdout_tail, stderr_tail FROM tasks WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is None or row["status"] not in ("running", "cancelling"):
                db.commit()
                return False
            returncode = result.get("returncode") if isinstance(result, dict) else None
            timed_out = bool(isinstance(result, dict) and (result.get("timed_out") or result.get("status") == "timed_out"))
            cancelled = row["status"] == "cancelling" or bool(
                isinstance(result, dict) and (result.get("cancelled") or result.get("status") == "cancelled")
            )
            if cancelled:
                status = "cancelled"
                failure_reason = (result.get("failure_reason") if isinstance(result, dict) else None) or "cancelled"
                if not error:
                    error = (result.get("error") if isinstance(result, dict) else None) or "Cancelled during execution"
            elif timed_out:
                status = "timed_out"
                failure_reason = "execution_timeout"
                if not error and isinstance(result, dict):
                    error = result.get("error") or "Execution timed out"
            elif error or returncode not in (0, None):
                status = "failed"
                failure_reason = (result.get("failure_reason") if isinstance(result, dict) else None) or "nonzero_exit"
            else:
                status = "completed"
                failure_reason = None
            stdout_tail = str(result.get("stdout", ""))[-4096:] if isinstance(result, dict) and "stdout" in result else (row["stdout_tail"] or "")
            stderr_tail = str(result.get("stderr", ""))[-4096:] if isinstance(result, dict) and "stderr" in result else (row["stderr_tail"] or "")
            cur = db.execute(
                "UPDATE tasks SET status=?,result_json=?,error=?,failure_reason=?,exit_code=?,stdout_tail=?,stderr_tail=?,progress_percent=CASE WHEN ?='completed' THEN 100 ELSE progress_percent END,updated_at=?,completed_at=? "
                "WHERE task_id=? AND status IN ('running','cancelling')",
                (
                    status,
                    canonical_json(result),
                    error,
                    failure_reason,
                    returncode if isinstance(returncode, int) else None,
                    stdout_tail,
                    stderr_tail,
                    status,
                    now,
                    now,
                    task_id,
                ),
            )
            db.commit()
            return cur.rowcount > 0

    def prune_task_history(self, retention_days: int = 30) -> dict[str, int]:
        """Delete terminal tasks and task logs older than retention_days."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(retention_days)))).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            stale_ids = [
                r["task_id"]
                for r in db.execute(
                    "SELECT task_id FROM tasks WHERE status IN ('completed','failed','cancelled','timed_out','interrupted','expired','rejected') "
                    "AND COALESCE(completed_at, updated_at) < ?",
                    (cutoff,),
                ).fetchall()
            ]
            logs_deleted = 0
            tasks_deleted = 0
            if stale_ids:
                placeholders = ",".join("?" for _ in stale_ids)
                logs_deleted = db.execute(
                    f"DELETE FROM task_logs WHERE task_id IN ({placeholders})", stale_ids
                ).rowcount
                tasks_deleted = db.execute(
                    f"DELETE FROM tasks WHERE task_id IN ({placeholders})", stale_ids
                ).rowcount
            db.commit()
        return {"tasks_deleted": tasks_deleted, "logs_deleted": logs_deleted}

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

    def add_document(
        self,
        title: str,
        body: str,
        source: str = "manual",
        *,
        owner_identity: str = "owner",
        origin_client_id: str = "",
        visibility: str = "owner_shared",
        project: str = "",
    ) -> str:
        if visibility not in {"owner_shared", "project_shared", "client_private", "restricted"}:
            raise ValueError("Unsupported context document visibility")
        canon_owner = canonical_owner_identity(owner_identity)
        hash_key = source + "\0" + title
        if visibility == "client_private" and not source.startswith("external-brain:"):
            hash_key += "\0" + origin_client_id
        if canon_owner != "owner":
            hash_key += "\0" + canon_owner
        doc_id = "doc_" + hashlib.sha256(hash_key.encode("utf-8")).hexdigest()[:16]
        now = utcnow()
        with self._lock, self.connect() as db:
            existing = db.execute(
                "SELECT owner_identity, origin_client_id, visibility FROM context_documents WHERE document_id=?",
                (doc_id,),
            ).fetchone()
            if existing is not None:
                if existing["owner_identity"] != canon_owner or (
                    existing["visibility"] == "client_private"
                    and existing["origin_client_id"] != origin_client_id
                ):
                    raise PermissionError("Cannot overwrite another owner or private client record")
            db.execute(
                """INSERT INTO context_documents(
                     document_id,title,body,source,updated_at,
                     owner_identity,origin_client_id,visibility,project
                   ) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(document_id) DO UPDATE SET
                     title=excluded.title,body=excluded.body,source=excluded.source,
                     updated_at=excluded.updated_at,owner_identity=excluded.owner_identity,
                     origin_client_id=excluded.origin_client_id,
                     visibility=excluded.visibility,project=excluded.project""",
                (doc_id, title, body, source, now, canon_owner, origin_client_id, visibility, project or ""),
            )
        return doc_id

    def get_document(
        self,
        document_id: str,
        offset: int = 0,
        limit: int = 12000,
        *,
        client_id: str | None = None,
        user_identity: str | None = None,
        is_admin: bool = False,
    ) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT document_id,title,source,updated_at,owner_identity,origin_client_id,"
                "visibility,project,length(body) AS total_chars,"
                "substr(body,?,?) AS body FROM context_documents WHERE document_id=?",
                (offset + 1, limit, document_id),
            ).fetchone()
        if row is None:
            return None
        if client_id is not None or user_identity is not None:
            canon_owner = canonical_owner_identity(user_identity)
            if row["owner_identity"] != canon_owner:
                return None
            vis = row["visibility"]
            if vis == "restricted" and not is_admin:
                return None
            if vis == "client_private" and row["origin_client_id"] != (client_id or ""):
                return None
        result = dict(row)
        result["offset"] = offset
        end = offset + len(result["body"])
        result["next_offset"] = end if end < result["total_chars"] else None
        return result

    def delete_document(
        self,
        document_id: str,
        *,
        client_id: str,
        user_identity: str,
        client_type: str = "",
        is_admin: bool = False,
    ) -> bool:
        canon_owner = canonical_owner_identity(user_identity)
        with self._lock, self.connect() as db:
            row = db.execute(
                "SELECT owner_identity, origin_client_id, visibility, source FROM context_documents WHERE document_id=?",
                (document_id,),
            ).fetchone()
            if row is None or row["owner_identity"] != canon_owner:
                return False
            vis = row["visibility"]
            if vis == "restricted" and not is_admin:
                raise PermissionError("Restricted document requires admin scope")
            if vis == "client_private" and row["origin_client_id"] != client_id:
                raise PermissionError("Private document belongs to another client")
            src = row["source"] or ""
            if client_type == "external-brain" and not (
                src.startswith("external-brain:")
                or (src.startswith(("workflow:", "workflow-shared:")) and (vis == "workflow_shared" or row["origin_client_id"] == client_id))
            ):
                raise PermissionError("External clients may delete only remembered memory or owned workflow records")
            db.execute("DELETE FROM context_documents WHERE document_id=?", (document_id,))
        return True

    def save_workflow(
        self,
        client_id: str,
        user_identity: str,
        workflow_id: str,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        """Create or revision-checkpoint a client-private or owner-shared workflow.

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
            "visibility",
        }
        if set(record) - allowed_fields:
            raise ValueError("workflow record contains unsupported fields")
        if record.get("status") not in {
            "planned", "running", "approval_required", "blocked", "completed",
            "failed", "rejected", "expired", "cancelled",
        }:
            raise ValueError("workflow status is invalid")
        req_vis = record.get("visibility", "client_private")
        if req_vis not in {"client_private", "owner_shared"}:
            raise ValueError("workflow visibility must be client_private or owner_shared")
        for key, value in record.items():
            if key in {"revision", "status", "visibility"}:
                continue
            if isinstance(value, str):
                if len(value) > 2000:
                    raise ValueError("workflow field exceeds the 2 KB limit")
            elif isinstance(value, list):
                if len(value) > 50 or any(not isinstance(item, str) or len(item) > 1000 for item in value):
                    raise ValueError("workflow list fields accept at most 50 strings of 1 KB each")
            else:
                raise ValueError("workflow fields must be strings, string lists, status, visibility, or revision")
        if record["revision"] < 0:
            raise ValueError("workflow revision cannot be negative")
        body = canonical_json(record)
        if len(body.encode("utf-8")) > 64_000:
            raise ValueError("workflow checkpoint exceeds the 64 KB limit")

        canon_owner = canonical_owner_identity(user_identity)
        if req_vis == "owner_shared":
            namespace = hashlib.sha256(
                ("shared\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
            ).hexdigest()
            source = "workflow-shared:" + client_id
            db_vis = "workflow_shared"
        else:
            namespace = hashlib.sha256(
                (client_id + "\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
            ).hexdigest()
            source = "workflow:" + client_id
            db_vis = "client_private"
        document_id = "workflow_" + namespace
        now = utcnow()
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body, owner_identity, origin_client_id, visibility FROM context_documents WHERE document_id=?",
                (document_id,),
            ).fetchone()
            if row is None:
                if record["revision"] != 0:
                    db.rollback()
                    raise ValueError("workflow revision conflict")
                next_revision = 1
                title = "Workflow " + workflow_id
                saved = {**record, "visibility": req_vis, "revision": next_revision}
                db.execute(
                    """INSERT INTO context_documents(
                         document_id,title,body,source,updated_at,
                         owner_identity,origin_client_id,visibility,project
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (document_id, title, canonical_json(saved), source, now, canon_owner, client_id, db_vis, ""),
                )
            else:
                if row["owner_identity"] != canon_owner or (
                    row["visibility"] == "client_private" and row["origin_client_id"] != client_id
                ):
                    db.rollback()
                    raise PermissionError("Workflow belongs to another owner or private client")
                current = json.loads(row["body"])
                if current.get("revision") != record["revision"]:
                    db.rollback()
                    raise ValueError("workflow revision conflict")
                next_revision = record["revision"] + 1
                saved = {**record, "visibility": req_vis, "revision": next_revision}
                db.execute(
                    """UPDATE context_documents
                       SET body=?, source=?, origin_client_id=?, updated_at=?
                       WHERE document_id=?""",
                    (canonical_json(saved), source, client_id, now, document_id),
                )
            db.commit()
        return {
            "document_id": document_id,
            "workflow_id": workflow_id,
            "revision": next_revision,
            "visibility": req_vis,
            "origin_client_id": client_id,
            "owner_identity": canon_owner,
            "updated_at": now,
        }

    def get_workflow(
        self, client_id: str, user_identity: str, workflow_id: str
    ) -> dict[str, Any] | None:
        if not all(isinstance(v, str) and v and len(v) <= 256 for v in
                   (client_id, user_identity, workflow_id)):
            raise ValueError("workflow identity fields must be non-empty strings of at most 256 characters")
        canon_owner = canonical_owner_identity(user_identity)
        private_ns = hashlib.sha256(
            (client_id + "\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        shared_ns = hashlib.sha256(
            ("shared\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        with self.connect() as db:
            row = db.execute(
                """SELECT document_id,body,updated_at,owner_identity,origin_client_id,visibility
                   FROM context_documents
                   WHERE document_id=? AND owner_identity=? AND visibility='client_private' AND origin_client_id=?""",
                ("workflow_" + private_ns, canon_owner, client_id),
            ).fetchone()
            if row is None:
                row = db.execute(
                    """SELECT document_id,body,updated_at,owner_identity,origin_client_id,visibility
                       FROM context_documents
                       WHERE document_id=? AND owner_identity=? AND visibility='workflow_shared'""",
                    ("workflow_" + shared_ns, canon_owner),
                ).fetchone()
        if row is None:
            return None
        return {
            "document_id": row["document_id"],
            "workflow_id": workflow_id,
            "record": json.loads(row["body"]),
            "visibility": "owner_shared" if row["visibility"] == "workflow_shared" else "client_private",
            "origin_client_id": row["origin_client_id"],
            "owner_identity": row["owner_identity"],
            "updated_at": row["updated_at"],
        }

    def _list_workflows_with_db(
        self, db: sqlite3.Connection, client_id: str, user_identity: str, limit: int = 12
    ) -> list[dict[str, Any]]:
        canon_owner = canonical_owner_identity(user_identity)
        rows = db.execute(
            """SELECT document_id,title,body,updated_at,origin_client_id,visibility
               FROM context_documents
               WHERE document_id LIKE 'workflow_%'
                 AND owner_identity=?
                 AND (visibility='workflow_shared' OR (visibility='client_private' AND origin_client_id=?))
               ORDER BY updated_at DESC LIMIT ?""",
            (canon_owner, client_id, max(1, min(limit, 50))),
        ).fetchall()
        out = []
        for r in rows:
            rec = json.loads(r["body"])
            wf_id = r["title"][len("Workflow "):] if r["title"].startswith("Workflow ") else r["document_id"]
            out.append({
                "workflow_id": wf_id,
                "document_id": r["document_id"],
                "objective": rec.get("objective", ""),
                "status": rec.get("status", "unknown"),
                "revision": rec.get("revision", 0),
                "visibility": "owner_shared" if r["visibility"] == "workflow_shared" else "client_private",
                "origin_client_id": r["origin_client_id"],
                "updated_at": r["updated_at"],
            })
        return out

    def list_workflows(
        self, client_id: str, user_identity: str, limit: int = 12
    ) -> list[dict[str, Any]]:
        with self.connect() as db:
            return self._list_workflows_with_db(db, client_id, user_identity, limit=limit)

    def delete_workflow(self, client_id: str, user_identity: str, workflow_id: str) -> bool:
        canon_owner = canonical_owner_identity(user_identity)
        private_ns = hashlib.sha256(
            (client_id + "\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        shared_ns = hashlib.sha256(
            ("shared\0" + canon_owner + "\0" + workflow_id).encode("utf-8")
        ).hexdigest()
        with self._lock, self.connect() as db:
            cur = db.execute(
                """DELETE FROM context_documents
                   WHERE owner_identity=? AND (
                     (document_id=? AND visibility='client_private' AND origin_client_id=?)
                     OR (document_id=? AND visibility='workflow_shared')
                   )""",
                (canon_owner, "workflow_" + private_ns, client_id, "workflow_" + shared_ns),
            )
            return cur.rowcount > 0

    def _query_context_with_db(
        self,
        db: sqlite3.Connection,
        query: str,
        limit: int = 10,
        *,
        client_id: str | None = None,
        user_identity: str | None = None,
        is_admin: bool = False,
        project: str | None = None,
    ) -> list[dict[str, Any]]:
        import re
        stop = {"the","and","for","with","from","this","that","what","how","can","you","your","my","please","is","of","to","in","a","an","it","on","our","do"}
        terms = list(dict.fromkeys(t for t in re.findall(r"[\w-]+",query.lower()) if len(t)>1 and t not in stop))[:24]
        if not terms:
            return []
        # Rank title hits, project hits, and distinct matching terms before recency.
        scores = " + ".join([
            "(CASE WHEN instr(lower(title),?)>0 THEN 4 ELSE 0 END "
            "+ CASE WHEN instr(lower(project),?)>0 THEN 2 ELSE 0 END "
            "+ CASE WHEN instr(lower(body),?)>0 THEN 1 ELSE 0 END)"
            for _ in terms
        ])
        params: list[Any] = [t for t in terms for _ in range(3)]
        where_parts = [
            "source NOT LIKE 'workflow:%'",
            "source NOT LIKE 'workflow-shared:%'",
            "document_id NOT LIKE 'workflow_%'",
            "relevance>0",
        ]
        if client_id is not None or user_identity is not None:
            canon_owner = canonical_owner_identity(user_identity)
            where_parts.append("owner_identity=?")
            params.append(canon_owner)
            if is_admin:
                where_parts.append(
                    "(visibility IN ('owner_shared','project_shared','restricted') "
                    "OR (visibility='client_private' AND origin_client_id=?))"
                )
            else:
                where_parts.append(
                    "(visibility IN ('owner_shared','project_shared') "
                    "OR (visibility='client_private' AND origin_client_id=?))"
                )
            where_parts.append("(source NOT LIKE 'chatgpt-import:%' OR visibility IN ('owner_shared','client_private','restricted'))")
            where_parts.append("(project NOT LIKE 'awarespan%' OR visibility IN ('client_private','restricted'))")
            params.append(client_id or "")
        else:
            where_parts.append("visibility IN ('owner_shared','project_shared')")
            where_parts.append("source NOT LIKE 'chatgpt-import:%'")
            where_parts.append("project NOT LIKE 'awarespan%'")
        if project:
            where_parts.append("project=?")
            params.append(project)
        rows = db.execute(
            f"""SELECT document_id,title,substr(body,1,600) AS snippet,source,updated_at,
                owner_identity,origin_client_id,visibility,project,
                ({scores}) AS relevance FROM context_documents
                WHERE {' AND '.join(where_parts)}
                ORDER BY relevance DESC,updated_at DESC,document_id LIMIT ?""",
            (*params,max(1,min(limit,6))),
        ).fetchall()
        out = []
        now_ts = datetime.now(timezone.utc).timestamp()
        for r in rows:
            item = {
                k: r[k]
                for k in (
                    "document_id", "title", "snippet", "source", "updated_at",
                    "owner_identity", "origin_client_id", "visibility", "project",
                )
            }
            try:
                age = max(0, int(now_ts - datetime.fromisoformat(r["updated_at"]).timestamp()))
            except ValueError:
                age = None
            item["age_seconds"] = age
            item["freshness"] = "fresh" if (age is not None and age <= 86400) else ("recent" if (age is not None and age <= 604800) else "stale")
            out.append(item)
        return out

    def query_context(
        self,
        query: str,
        limit: int = 10,
        *,
        client_id: str | None = None,
        user_identity: str | None = None,
        is_admin: bool = False,
        project: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.connect() as db:
            return self._query_context_with_db(
                db,
                query,
                limit,
                client_id=client_id,
                user_identity=user_identity,
                is_admin=is_admin,
                project=project,
            )

    def query_context_bundle(
        self,
        query: str,
        limit: int = 10,
        *,
        client_id: str,
        user_identity: str,
        is_admin: bool = False,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Execute context search, workflow discovery, and task checkpoints on one SQLite connection."""
        with self.connect() as db:
            results = self._query_context_with_db(
                db,
                query,
                limit,
                client_id=client_id,
                user_identity=user_identity,
                is_admin=is_admin,
                project=project,
            )
            workflows = self._list_workflows_with_db(db, client_id, user_identity, limit=10)
            checkpoints = db.execute(
                """SELECT task_id,target_node,operation,status,requires_approval,approved,
                          created_at,updated_at,completed_at
                   FROM tasks WHERE client_id=? AND user_identity=?
                   ORDER BY updated_at DESC,task_id DESC LIMIT 12""",
                (client_id, user_identity),
            ).fetchall()
        return {
            "query": query,
            "results": results,
            "workflow_checkpoints": workflows,
            "execution_checkpoints": [dict(r) for r in checkpoints],
        }

    def upsert_workflow_schedule(self, record: dict[str, Any]) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        interval = max(60, min(int(record["interval_seconds"]), 2_592_000))
        next_run = record.get("next_run_at") or (now_dt + timedelta(seconds=interval)).isoformat()
        with self._lock, self.connect() as db:
            db.execute(
                """INSERT INTO workflow_schedules(
                     schedule_id,client_id,user_identity,target_node,operation,payload_json,
                     interval_seconds,enabled,next_run_at,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(schedule_id) DO UPDATE SET
                     target_node=excluded.target_node,operation=excluded.operation,
                     payload_json=excluded.payload_json,interval_seconds=excluded.interval_seconds,
                     enabled=excluded.enabled,next_run_at=excluded.next_run_at,updated_at=excluded.updated_at""",
                (
                    record["schedule_id"],
                    record["client_id"],
                    record["user_identity"],
                    record["target_node"],
                    record["operation"],
                    canonical_json(record.get("payload", {})),
                    interval,
                    int(bool(record.get("enabled", True))),
                    next_run,
                    now,
                    now,
                ),
            )
            row = db.execute("SELECT * FROM workflow_schedules WHERE schedule_id=?", (record["schedule_id"],)).fetchone()
        return self._schedule_dict(row)

    @staticmethod
    def _schedule_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json"))
        d["enabled"] = bool(d["enabled"])
        return d

    def list_workflow_schedules(self, *, client_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as db:
            if client_id:
                rows = db.execute("SELECT * FROM workflow_schedules WHERE client_id=? ORDER BY created_at DESC", (client_id,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM workflow_schedules ORDER BY created_at DESC").fetchall()
        return [self._schedule_dict(r) for r in rows]

    def cancel_workflow_schedule(self, schedule_id: str, client_id: str | None = None) -> dict[str, Any] | None:
        now = utcnow()
        with self._lock, self.connect() as db:
            if client_id:
                cur = db.execute("UPDATE workflow_schedules SET enabled=0,updated_at=? WHERE schedule_id=? AND client_id=?", (now, schedule_id, client_id))
            else:
                cur = db.execute("UPDATE workflow_schedules SET enabled=0,updated_at=? WHERE schedule_id=?", (now, schedule_id))
            if cur.rowcount == 0:
                return None
            row = db.execute("SELECT * FROM workflow_schedules WHERE schedule_id=?", (schedule_id,)).fetchone()
        return self._schedule_dict(row) if row else None

    def dispatch_due_schedules(self) -> list[dict[str, Any]]:
        """Trigger enabled schedules whose next_run_at has arrived using idempotency keys."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        dispatched: list[dict[str, Any]] = []
        with self._lock, self.connect() as db:
            rows = db.execute(
                "SELECT * FROM workflow_schedules WHERE enabled=1 AND next_run_at<=?",
                (now,),
            ).fetchall()
        for row in rows:
            sched = self._schedule_dict(row)
            window = sched["next_run_at"][:19]
            idem_key = f"sched:{sched['schedule_id']}:{window}"
            task_id = "task_" + secrets.token_hex(12)
            # Scheduled automation preserves existing approval gates: shell/destructive ops require approval.
            from control_plane.authorization.scopes import ScopeValidator
            needs_approval = ScopeValidator.requires_explicit_approval(sched["operation"]) or ScopeValidator.requires_payload_approval(sched["operation"], sched["payload"])
            created, _ = self.create_or_reuse_task(
                {
                    "task_id": task_id,
                    "target_node": sched["target_node"],
                    "operation": sched["operation"],
                    "payload": sched["payload"],
                    "required_scope": "terminal:execute",
                    "client_id": sched["client_id"],
                    "user_identity": sched["user_identity"],
                    "requires_approval": needs_approval,
                    "idempotency_key": idem_key,
                    "idempotent": not needs_approval,
                }
            )
            next_run = (now_dt + timedelta(seconds=sched["interval_seconds"])).isoformat()
            with self._lock, self.connect() as db:
                db.execute(
                    "UPDATE workflow_schedules SET last_run_at=?,next_run_at=?,last_task_id=?,last_status=?,updated_at=? WHERE schedule_id=?",
                    (now, next_run, created["task_id"], created["status"], now, sched["schedule_id"]),
                )
            dispatched.append({"schedule_id": sched["schedule_id"], "task_id": created["task_id"], "status": created["status"]})
        return dispatched

    def upsert_cloud_provider(self, record: dict[str, Any]) -> dict[str, Any]:
        now = utcnow()
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT config_json FROM cloud_providers WHERE provider=?",
                (record["provider"],),
            ).fetchone()
            merged_config = json.loads(existing["config_json"]) if existing else {}
            if isinstance(record.get("config"), dict):
                # Never persist raw tokens or secrets in config_json; only references/labels.
                for k, v in record["config"].items():
                    if any(s in str(k).lower() for s in ("secret", "token", "password", "key")):
                        continue
                    merged_config[k] = v
            db.execute(
                """INSERT INTO cloud_providers(
                     provider,display_name,auth_state,account_id,account_name,
                     capabilities_json,missing_permissions_json,quotas_json,
                     expenditure_json,config_json,error,last_synced_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(provider) DO UPDATE SET
                     display_name=excluded.display_name,
                     auth_state=excluded.auth_state,
                     account_id=COALESCE(excluded.account_id, cloud_providers.account_id),
                     account_name=COALESCE(excluded.account_name, cloud_providers.account_name),
                     capabilities_json=excluded.capabilities_json,
                     missing_permissions_json=excluded.missing_permissions_json,
                     quotas_json=excluded.quotas_json,
                     expenditure_json=excluded.expenditure_json,
                     config_json=excluded.config_json,
                     error=excluded.error,
                     last_synced_at=COALESCE(excluded.last_synced_at, cloud_providers.last_synced_at),
                     updated_at=excluded.updated_at""",
                (
                    record["provider"],
                    record.get("display_name", record["provider"]),
                    record.get("auth_state", "not_connected"),
                    record.get("account_id"),
                    record.get("account_name"),
                    canonical_json(record.get("capabilities", [])),
                    canonical_json(record.get("missing_permissions", [])),
                    canonical_json(record.get("quotas", {})),
                    canonical_json(record.get("expenditure", {})),
                    canonical_json(merged_config),
                    record.get("error"),
                    record.get("last_synced_at"),
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM cloud_providers WHERE provider=?", (record["provider"],)
            ).fetchone()
            db.commit()
        return self._cloud_provider_dict(row)

    def get_cloud_provider(self, provider: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM cloud_providers WHERE provider=?", (provider,)
            ).fetchone()
        return self._cloud_provider_dict(row) if row else None

    def list_cloud_providers(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM cloud_providers ORDER BY provider").fetchall()
        return [self._cloud_provider_dict(r) for r in rows]

    @staticmethod
    def _cloud_provider_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["capabilities"] = json.loads(d.pop("capabilities_json"))
        d["missing_permissions"] = json.loads(d.pop("missing_permissions_json"))
        d["quotas"] = json.loads(d.pop("quotas_json"))
        d["expenditure"] = json.loads(d.pop("expenditure_json"))
        d["config"] = json.loads(d.pop("config_json"))
        return d

    def replace_cloud_resources(self, provider: str, resources: list[dict[str, Any]], synced_at: str) -> int:
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM cloud_resources WHERE provider=?", (provider,))
            for res in resources:
                db.execute(
                    """INSERT INTO cloud_resources(resource_id,provider,resource_type,name,region,health,metadata_json,synced_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        res["resource_id"],
                        provider,
                        res["resource_type"],
                        res["name"],
                        res.get("region") or "unknown",
                        res.get("health") or "unknown",
                        canonical_json(res.get("metadata", {})),
                        synced_at,
                    ),
                )
            db.commit()
        return len(resources)

    def list_cloud_resources(
        self,
        *,
        provider: str | None = None,
        resource_type: str | None = None,
        health: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if provider:
            clauses.append("provider=?")
            params.append(provider)
        if resource_type:
            clauses.append("resource_type=?")
            params.append(resource_type)
        if health:
            clauses.append("health=?")
            params.append(health)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as db:
            rows = db.execute(
                f"SELECT * FROM cloud_resources {where} ORDER BY provider, resource_type, name LIMIT ?",
                (*params, max(1, min(int(limit), 500))),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["metadata"] = json.loads(d.pop("metadata_json"))
            out.append(d)
        return out

    def register_browser_session(
        self,
        *,
        session_id: str,
        node_id: str,
        browser: str,
        profile_label: str,
        permissions: list[str],
        authorized_tabs: list[dict[str, Any]],
        ttl_seconds: int = 3600,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        bounded_ttl = max(60, min(int(ttl_seconds), 28800))
        expires_at = (now_dt + timedelta(seconds=bounded_ttl)).isoformat()
        with self._lock, self.connect() as db:
            db.execute(
                """INSERT INTO browser_sessions(
                     session_id,node_id,browser,profile_label,permissions_json,
                     authorized_tabs_json,status,created_at,expires_at,last_heartbeat_at,revoked_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,NULL)
                   ON CONFLICT(session_id) DO UPDATE SET
                     permissions_json=excluded.permissions_json,
                     authorized_tabs_json=excluded.authorized_tabs_json,
                     status='active',expires_at=excluded.expires_at,
                     last_heartbeat_at=excluded.last_heartbeat_at,revoked_at=NULL""",
                (
                    session_id,
                    node_id,
                    browser,
                    profile_label,
                    canonical_json(permissions),
                    canonical_json(authorized_tabs),
                    "active",
                    now,
                    expires_at,
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        return self._browser_session_dict(row)

    @staticmethod
    def _browser_session_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["permissions"] = json.loads(d.pop("permissions_json"))
        d["authorized_tabs"] = json.loads(d.pop("authorized_tabs_json"))
        return d

    def list_browser_sessions(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        now = utcnow()
        with self._lock, self.connect() as db:
            db.execute(
                "UPDATE browser_sessions SET status='expired' WHERE status='active' AND expires_at<=?",
                (now,),
            )
            query = (
                "SELECT * FROM browser_sessions ORDER BY created_at DESC"
                if include_inactive
                else "SELECT * FROM browser_sessions WHERE status='active' ORDER BY created_at DESC"
            )
            rows = db.execute(query).fetchall()
        return [self._browser_session_dict(r) for r in rows]

    def revoke_browser_session(self, session_id: str) -> dict[str, Any] | None:
        now = utcnow()
        with self._lock, self.connect() as db:
            cur = db.execute(
                "UPDATE browser_sessions SET status='revoked',revoked_at=? WHERE session_id=? AND status='active'",
                (now, session_id),
            )
            if cur.rowcount == 0:
                row = db.execute(
                    "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
                ).fetchone()
                return self._browser_session_dict(row) if row else None
            row = db.execute(
                "SELECT * FROM browser_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        return self._browser_session_dict(row) if row else None



_store: SQLiteStore | None = None
_store_path: str | None = None


def get_store() -> SQLiteStore:
    global _store, _store_path
    path = os.environ.get("PAI_DB_PATH")
    if _store is None or path != _store_path:
        _store = SQLiteStore(path)
        _store_path = path
    return _store
