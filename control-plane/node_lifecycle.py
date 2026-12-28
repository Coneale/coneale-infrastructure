"""Registry operations never power off or erase the underlying device."""

from datetime import datetime, timezone
from control_plane.execution_placement import is_control_plane_node


def protected(node):
    meta = node.get("metadata") or {}
    return (
        is_control_plane_node(node)
        or node.get("node_id") == "pi5"
        or node.get("tier") == "primary_worker"
        or meta.get("pinned") is True
        or meta.get("essential") is True
    )


def mutate(store, node_id, *, remove=False):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM nodes WHERE node_id=?", (node_id,)).fetchone()
        if row is None:
            return False
        import json

        node = dict(row)
        node["metadata"] = json.loads(node["metadata_json"])
        if protected(node):
            raise PermissionError(
                "Pinned, primary-worker or control-plane node is protected"
            )
        active = db.execute(
            "SELECT 1 FROM tasks WHERE target_node=? AND status IN ('running','cancelling')",
            (node_id,),
        ).fetchone()
        if active:
            raise ValueError(
                "Node has active tasks; cancel and verify completion first"
            )
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "managed_node_sessions" in tables:
            # Do not discard a provider deadline or running-session watchdog.
            if node_id == "lightning-01":
                raise ValueError(
                    "Provider-managed node requires a separately reviewed retirement"
                )
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            "UPDATE tasks SET status='cancelled',error='Node access revoked',updated_at=?,completed_at=? WHERE target_node=? AND status IN ('queued','approval_required','waiting_for_worker')",
            (now, now, node_id),
        )
        db.execute(
            "UPDATE workflow_schedules SET enabled=0,updated_at=? WHERE target_node=?",
            (now, node_id),
        )
        db.execute(
            "UPDATE browser_sessions SET status='revoked',revoked_at=? WHERE node_id=?",
            (now, node_id),
        )
        if remove:
            db.execute("DELETE FROM browser_sessions WHERE node_id=?", (node_id,))
            db.execute("DELETE FROM node_metrics WHERE node_id=?", (node_id,))
            db.execute("DELETE FROM nodes WHERE node_id=?", (node_id,))
        else:
            db.execute(
                "UPDATE nodes SET node_token_hash=NULL,last_seen=NULL,access_revoked=1 WHERE node_id=?",
                (node_id,),
            )
        db.commit()
        return True
