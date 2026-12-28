"""Owner-admin SSH registration; independent of execution-worker enrollment."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from control_plane import ssh_nodes
from control_plane.storage import get_store
from control_plane.audit.logger import AuditLogger
from ..auth.middleware import require_scope

router = APIRouter()


class SSHRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=100)
    policy: Literal["read_only", "operator", "admin"] = "read_only"
    enabled: bool = False
    allowed_client_ids: list[str] = Field(default_factory=list, max_length=32)


def audit(client, target, action):
    AuditLogger(store=get_store()).log(
        client["client_id"],
        client["user"],
        target,
        "ssh-node:" + action,
        target,
        "not_required",
        "success",
    )


@router.get("/ssh-nodes")
def list_ssh_nodes(client=Depends(require_scope("nodes:read"))):
    rows = ssh_nodes.inventory(get_store())
    # Ordinary clients see only their own explicitly assigned registrations.
    if "nodes:admin" not in client["scopes"]:
        rows = [r for r in rows if client["client_id"] in r["allowed_client_ids"]]
    return {"ssh_nodes": rows}


@router.get("/ssh-nodes/candidates")
def eligible_ssh_devices(client=Depends(require_scope("nodes:admin"))):
    try:
        return {"devices": ssh_nodes.candidates()}
    except (ValueError, OSError):
        raise HTTPException(
            409,
            "Reviewed SSH registry unavailable or unsafe; owner administration required",
        )


@router.put("/ssh-nodes/{target}")
def save_ssh_node(
    target: str, body: SSHRegistration, client=Depends(require_scope("nodes:admin"))
):
    try:
        row = ssh_nodes.save(
            get_store(),
            target,
            body.label,
            body.policy,
            body.enabled,
            body.allowed_client_ids,
        )
    except (ValueError, OSError):
        raise HTTPException(
            400,
            "Registration must reference a valid reviewed SSH target within its privilege ceiling",
        )
    audit(client, target, "configure")
    return row


@router.post("/ssh-nodes/{target}/validate")
def validate_ssh_node(target: str, client=Depends(require_scope("nodes:admin"))):
    try:
        result = ssh_nodes.validate(get_store(), target)
    except (ValueError, OSError):
        raise HTTPException(
            409,
            "SSH probe could not use the reviewed configuration; check service identity and key access",
        )
    audit(client, target, "validate")
    return result


class SSHRemoval(BaseModel):
    confirm_target: str


@router.post("/ssh-nodes/{target}/remove")
def remove_ssh_node(
    target: str, body: SSHRemoval, client=Depends(require_scope("nodes:admin"))
):
    if body.confirm_target != target:
        raise HTTPException(400, "Confirm the exact SSH target")
    ssh_nodes.initialize(get_store())
    with get_store().connect() as db:
        cur = db.execute("DELETE FROM ssh_nodes WHERE target=?", (target,))
    if not cur.rowcount:
        raise HTTPException(404, "SSH registration not found")
    audit(client, target, "remove")
    return {"status": "removed", "device_unchanged": True, "ssh_config_unchanged": True}
