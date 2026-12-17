"""Consent-based browser session registration, inspection, and revocation."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from control_plane.audit.logger import AuditLogger
from control_plane.authorization.scopes import ScopeValidator
from control_plane.storage import get_store

from ..auth.middleware import get_current_client, require_scope

router = APIRouter()

ALLOWED_BROWSER_PERMISSIONS = frozenset({"page:inspect", "tab:screenshot", "tab:navigate"})


class BrowserSessionCreateBody(BaseModel):
    node_id: str = Field(default="auto", min_length=1, max_length=80)
    browser: str = Field(default="chrome", pattern=r"^(chrome|edge|chromium)$")
    profile_label: str = Field(default="owner", min_length=1, max_length=80)
    permissions: list[str] = Field(default_factory=lambda: ["page:inspect", "tab:screenshot"], max_length=8)
    authorized_tabs: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    ttl_seconds: int = Field(default=3600, ge=60, le=28800)


@router.get("/browser/sessions")
def list_browser_sessions(
    include_inactive: bool = False,
    client: dict = Depends(require_scope("nodes:read")),
):
    store = get_store()
    sessions = store.list_browser_sessions(include_inactive=include_inactive)
    graphical_workers = [
        {
            "node_id": n["node_id"],
            "status": n["status"],
            "desktop_session": (n.get("metadata") or {}).get("desktop_session"),
            "browser_available": bool((n.get("metadata") or {}).get("browser_available")),
            "browser_binary": (n.get("metadata") or {}).get("browser_binary"),
        }
        for n in store.list_nodes()
        if "graphical" in (n.get("capabilities") or [])
        or (n.get("metadata") or {}).get("desktop_available")
        or (n.get("metadata") or {}).get("browser_available")
    ]
    return {
        "sessions": sessions,
        "count": len(sessions),
        "graphical_workers": graphical_workers,
    }


@router.post("/browser/sessions", status_code=201)
def register_browser_session(
    body: BrowserSessionCreateBody,
    request: Request,
    client: dict = Depends(get_current_client),
):
    if client["client_type"] == "external-brain" or not (
        ScopeValidator.has_scope(client["scopes"], "nodes:admin")
        or ScopeValidator.has_scope(client["scopes"], "deploy:execute")
    ):
        raise HTTPException(403, "Registering an authorized browser session requires owner privileges")
    invalid = set(body.permissions) - ALLOWED_BROWSER_PERMISSIONS
    if invalid:
        raise HTTPException(400, f"Unsupported browser permissions: {sorted(invalid)}")
    target_node = body.node_id
    if target_node == "auto":
        from control_plane.execution_placement import explain_worker_placement
        decision = explain_worker_placement(
            get_store().list_nodes(),
            target_node="auto",
            require_browser=True,
            preferred_node="pi5",
        )
        if not decision["selected_node"]:
            raise HTTPException(409, decision["explanation"])
        target_node = decision["selected_node"]
    session_id = "bsess_" + secrets.token_hex(12)
    session = get_store().register_browser_session(
        session_id=session_id,
        node_id=target_node,
        browser=body.browser,
        profile_label=body.profile_label,
        permissions=sorted(set(body.permissions)),
        authorized_tabs=body.authorized_tabs,
        ttl_seconds=body.ttl_seconds,
    )
    AuditLogger().log(
        client["client_id"],
        client["user"],
        target_node,
        "browser:session_connect",
        session_id,
        "approved",
        "active",
        request.client.host if request.client else None,
    )
    return session


@router.post("/browser/sessions/{session_id}/revoke")
def revoke_browser_session(
    session_id: str,
    request: Request,
    client: dict = Depends(get_current_client),
):
    if client["client_type"] == "external-brain" or not (
        ScopeValidator.has_scope(client["scopes"], "nodes:admin")
        or ScopeValidator.has_scope(client["scopes"], "tasks:approve")
    ):
        raise HTTPException(403, "Revoking a browser session requires owner authorization")
    session = get_store().revoke_browser_session(session_id)
    if not session:
        raise HTTPException(404, "Browser session not found")
    AuditLogger().log(
        client["client_id"],
        client["user"],
        session["node_id"],
        "browser:session_revoke",
        session_id,
        "approved",
        session["status"],
        request.client.host if request.client else None,
    )
    return session
