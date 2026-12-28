"""Explicit personal-context indexing and scoped search endpoints."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, model_validator

from control_plane.audit.logger import AuditLogger
from control_plane.storage import get_store

from ..auth.middleware import require_scope

router = APIRouter()


def _is_context_admin(client: dict) -> bool:
    return client.get("client_type") != "external-brain" and "nodes:admin" in set(client.get("scopes") or ())


class ContextQuery(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=10, ge=1, le=50)
    project: str | None = Field(default=None, max_length=120)


class ContextIndexBody(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1)
    source: str = Field(default="manual", max_length=1024)
    visibility: Literal["owner_shared", "project_shared", "client_private", "restricted"] = "owner_shared"
    project: str = Field(default="", max_length=120)
    owner_identity: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def limit_document(self):
        if len(self.body.encode("utf-8")) > 1_000_000:
            raise ValueError("context document exceeds 1 MiB")
        if len(json.dumps({"title": self.title, "source": self.source})) > 4096:
            raise ValueError("context metadata exceeds 4 KiB")
        return self


@router.post("/context/index")
def index_context(
    body: ContextIndexBody, client: dict = Depends(require_scope("context:write"))
):
    if client["client_type"] == "external-brain":
        raise HTTPException(403, "External brains must use the provenance-scoped remember endpoint")
    owner_id = body.owner_identity or client["user"]
    try:
        document_id = get_store().add_document(
            body.title,
            body.body,
            body.source,
            owner_identity=owner_id,
            origin_client_id=client["client_id"],
            visibility=body.visibility,
            project=body.project,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    AuditLogger().log(
        client["client_id"],
        client["user"],
        "personal-context",
        "context:index",
        body.source,
        "not_required",
        "success",
        None,
        {
            "document_id": document_id,
            "visibility": body.visibility,
            "project": body.project,
            "body_bytes": len(body.body.encode("utf-8")),
        },
    )
    return {"document_id": document_id, "status": "indexed", "visibility": body.visibility, "project": body.project}


@router.post("/context/query")
def query_context(
    body: ContextQuery, client: dict = Depends(require_scope("context:read"))
):
    return get_store().query_context_bundle(
        body.query,
        body.limit,
        client_id=client["client_id"],
        user_identity=client["user"],
        is_admin=_is_context_admin(client),
        project=body.project,
    )



class ExternalMemoryBody(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str = Field(min_length=1, max_length=24000)
    kind: str = Field(pattern=r"^(memory|conversation)$", default="memory")
    owner_confirmed: bool = False
    visibility: Literal["owner_shared", "project_shared", "client_private"] | None = None
    project: str = Field(default="", max_length=120)

    @model_validator(mode="after")
    def validate_memory(self):
        if not self.owner_confirmed:
            raise ValueError("Explicit owner confirmation is required")
        if len(self.body.encode("utf-8")) > 96000:
            raise ValueError("Record exceeds 96 KiB")
        if self.visibility is None:
            # Owner-approved summaries are shared across this owner's authorized clients
            # unless the caller explicitly marks a session-only record private.
            self.visibility = "owner_shared"
        return self


@router.post("/context/remember")
def remember_context(body: ExternalMemoryBody, client: dict = Depends(require_scope("context:write"))):
    # A client cannot impersonate another source or overwrite ordinary indexed docs.
    # Content-addressed source makes an identical retry idempotent while distinguishing provenance.
    import hashlib
    digest = hashlib.sha256(body.body.encode("utf-8")).hexdigest()
    source = f"external-brain:{client['client_id']}:{body.kind}:{digest}"
    try:
        document_id = get_store().add_document(
            body.title,
            body.body,
            source,
            owner_identity=client["user"],
            origin_client_id=client["client_id"],
            visibility=body.visibility,
            project=body.project,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    AuditLogger().log(client["client_id"], client["user"], "personal-context",
                      "context:remember", document_id, "owner_confirmation_asserted",
                      "success", None, {"kind": body.kind, "visibility": body.visibility, "project": body.project, "body_bytes": len(body.body.encode("utf-8"))})
    return {
        "document_id": document_id,
        "status": "indexed",
        "source": source,
        "visibility": body.visibility,
        "origin_client_id": client["client_id"],
        "project": body.project,
    }


class WorkflowCheckpointBody(BaseModel):
    model_config = {"extra": "forbid"}
    revision: int = Field(ge=0)
    objective: str = Field(min_length=1, max_length=2000)
    status: Literal["planned", "running", "approval_required", "blocked", "completed", "failed", "rejected", "expired", "cancelled"]
    completed: list[str] = Field(default_factory=list, max_length=50)
    pending: list[str] = Field(default_factory=list, max_length=50)
    next_action: str = Field(default="", max_length=2000)
    references: list[str] = Field(default_factory=list, max_length=50)
    artifact_refs: list[str] = Field(default_factory=list, max_length=50)
    task_ids: list[str] = Field(default_factory=list, max_length=50)
    dependencies: list[str] = Field(default_factory=list, max_length=50)
    repositories: list[str] = Field(default_factory=list, max_length=50)
    acceptance: list[str] = Field(default_factory=list, max_length=50)
    evidence: list[str] = Field(default_factory=list, max_length=50)
    blockers: list[str] = Field(default_factory=list, max_length=50)
    visibility: Literal["client_private", "owner_shared"] = "owner_shared"

    @model_validator(mode="after")
    def bounded_list_items(self):
        for name in ("completed", "pending", "references", "artifact_refs", "task_ids",
                     "dependencies", "repositories", "acceptance", "evidence", "blockers"):
            if any(not isinstance(item, str) or len(item) > 1000 for item in getattr(self, name)):
                raise ValueError(f"{name} entries must be strings of at most 1000 characters")
        if len(self.model_dump_json().encode("utf-8")) > 64000:
            raise ValueError("workflow checkpoint exceeds 64 KB")
        return self


@router.post("/context/workflows/{workflow_id}")
def save_workflow_checkpoint(
    workflow_id: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"),
    body: WorkflowCheckpointBody = ...,
    client: dict = Depends(require_scope("context:write")),
):
    try:
        result = get_store().save_workflow(
            client["client_id"], client["user"], workflow_id, body.model_dump()
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        status = 409 if "revision conflict" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    AuditLogger().log(
        client["client_id"], client["user"], "personal-context", "workflow:checkpoint",
        workflow_id, "not_required", "success", None,
        {"revision": result["revision"], "status": body.status, "visibility": body.visibility},
    )
    return result | {"status": body.status}


@router.get("/context/workflows/{workflow_id}")
def read_workflow_checkpoint(
    workflow_id: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"),
    client: dict = Depends(require_scope("context:read")),
):
    result = get_store().get_workflow(client["client_id"], client["user"], workflow_id)
    if result is None:
        raise HTTPException(404, "Workflow not found")
    return result


@router.delete("/context/workflows/{workflow_id}")
def delete_workflow_checkpoint(
    workflow_id: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"),
    client: dict = Depends(require_scope("context:write")),
):
    deleted = get_store().delete_workflow(client["client_id"], client["user"], workflow_id)
    if not deleted:
        raise HTTPException(404, "Workflow not found")
    AuditLogger().log(
        client["client_id"], client["user"], "personal-context", "workflow:delete",
        workflow_id, "not_required", "success",
    )
    return {"workflow_id": workflow_id, "status": "deleted"}


@router.get("/context/documents/{document_id}")
def read_context_document(
    document_id: str = Path(pattern=r"^doc_[0-9a-f]{16}$"),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    limit: int = Query(default=12000, ge=1, le=12000),
    client: dict = Depends(require_scope("context:read")),
):
    result = get_store().get_document(
        document_id,
        offset,
        limit,
        client_id=client["client_id"],
        user_identity=client["user"],
        is_admin=_is_context_admin(client),
    )
    if result is None:
        raise HTTPException(404, "Document not found")
    return result


@router.delete("/context/documents/{document_id}")
def remove_context_document(
    document_id: str = Path(pattern=r"^doc_[0-9a-f]{16}$"),
    client: dict = Depends(require_scope("context:write")),
):
    try:
        deleted = get_store().delete_document(
            document_id,
            client_id=client["client_id"],
            user_identity=client["user"],
            client_type=client["client_type"],
            is_admin=_is_context_admin(client),
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "Document not found")
    AuditLogger().log(
        client["client_id"], client["user"], "personal-context", "context:delete",
        document_id, "not_required", "success",
    )
    return {"document_id": document_id, "status": "deleted"}


class WorkflowScheduleBody(BaseModel):
    schedule_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    target_node: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9._-]+$")
    operation: Literal["exec", "shell", "service_status"]
    payload: dict = Field(default_factory=dict)
    interval_seconds: int = Field(default=3600, ge=60, le=2_592_000)


@router.get("/workflows/schedules")
def list_schedules(client: dict = Depends(require_scope("context:read"))):
    owner_filter = None if "nodes:admin" in client["scopes"] else client["client_id"]
    rows = get_store().list_workflow_schedules(client_id=owner_filter)
    return {"schedules": rows, "count": len(rows)}


@router.post("/workflows/schedules", status_code=201)
def create_schedule(
    body: WorkflowScheduleBody,
    client: dict = Depends(require_scope("terminal:execute")),
):
    from control_plane.execution_placement import is_control_plane_node_id, PLACEMENT_ERROR
    if is_control_plane_node_id(body.target_node):
        raise HTTPException(403, PLACEMENT_ERROR)
    saved = get_store().upsert_workflow_schedule(
        {
            "schedule_id": body.schedule_id,
            "client_id": client["client_id"],
            "user_identity": client["user"],
            "target_node": body.target_node,
            "operation": body.operation,
            "payload": body.payload,
            "interval_seconds": body.interval_seconds,
            "enabled": True,
        }
    )
    AuditLogger().log(
        client["client_id"], client["user"], body.target_node,
        "workflow:schedule_create", body.schedule_id, "not_required", "enabled",
    )
    return saved


@router.post("/workflows/schedules/{schedule_id}/cancel")
def cancel_schedule(
    schedule_id: str,
    client: dict = Depends(require_scope("context:write")),
):
    owner_filter = None if "nodes:admin" in client["scopes"] else client["client_id"]
    cancelled = get_store().cancel_workflow_schedule(schedule_id, client_id=owner_filter)
    if not cancelled:
        raise HTTPException(404, "Workflow schedule not found")
    AuditLogger().log(
        client["client_id"], client["user"], cancelled["target_node"],
        "workflow:schedule_cancel", schedule_id, "not_required", "cancelled",
    )
    return cancelled


@router.get("/context/imports")
def list_archive_imports(client: dict = Depends(require_scope("context:read"))):
    if not _is_context_admin(client):
        raise HTTPException(403, "Private archive job inventory requires owner admin access")
    from control_plane.chatgpt_import import list_chatgpt_import_jobs
    jobs = list_chatgpt_import_jobs(get_store(), owner_identity=client["user"])
    return {"jobs": jobs, "count": len(jobs)}


@router.delete("/context/imports/{archive_sha256}")
def delete_archive_import(
    archive_sha256: str = Path(pattern=r"^[0-9a-f]{64}$"),
    client: dict = Depends(require_scope("context:write")),
):
    if not _is_context_admin(client):
        raise HTTPException(403, "Private archive deletion requires owner admin access")
    from control_plane.chatgpt_import import delete_chatgpt_import
    res = delete_chatgpt_import(get_store(), owner_identity=client["user"], archive_sha256=archive_sha256)
    AuditLogger().log(
        client["client_id"], client["user"], "personal-context", "chatgpt_import:delete",
        archive_sha256[:16], "not_required", "success",
    )
    return res
