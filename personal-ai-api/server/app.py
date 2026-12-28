"""Personal AI API application."""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from control_plane.authorization.scopes import ADMIN_SCOPES
from control_plane.storage import get_store, utcnow

from ..routes.auth import router as auth_router
from ..routes.browser import router as browser_router
from ..routes.cloud import router as cloud_router
from ..routes.context import router as context_router
from ..routes.health import router as health_router
from ..routes.gateway import router as gateway_router
from ..routes.nodes import router as nodes_router
from ..routes.tasks import router as tasks_router
from ..routes.ssh_nodes import router as ssh_nodes_router

LOG = logging.getLogger(__name__)


def _scheduler_interval_seconds() -> float:
    raw = os.environ.get("PAI_SCHEDULER_INTERVAL_SECONDS", "15")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 15.0


async def _workflow_scheduler_loop(interval: float) -> None:
    """Periodically evaluate due centrally stored workflow schedules on Oracle."""
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(get_store().dispatch_due_schedules)
            from control_plane.cloud.lightning import manager
            lifecycle=await asyncio.to_thread(manager,get_store())
            if lifecycle is not None:await asyncio.to_thread(lifecycle.tick)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOG.warning("Workflow schedule dispatch pass failed (%s)", type(exc).__name__)


def _bootstrap_admin() -> None:
    token = os.environ.get("PAI_BOOTSTRAP_TOKEN")
    if not token:
        return
    store = get_store()
    with store.connect() as db:
        db.execute(
            "INSERT INTO clients(client_id,client_type,user_identity,created_at,revoked) VALUES('bootstrap-admin','admin','owner',?,0) "
            "ON CONFLICT(client_id) DO UPDATE SET revoked=0",
            (utcnow(),),
        )
        db.execute(
            "INSERT INTO tokens(token_hash,client_id,scopes_json,created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(token_hash) DO UPDATE SET revoked=0",
            (
                store.token_hash(token),
                "bootstrap-admin",
                json.dumps(sorted(ADMIN_SCOPES)),
                utcnow(),
            ),
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    _bootstrap_admin()
    interval = _scheduler_interval_seconds()
    scheduler_task = asyncio.create_task(_workflow_scheduler_loop(interval)) if interval > 0 else None
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
            await asyncio.gather(scheduler_task, return_exceptions=True)


app = FastAPI(
    title="Coneale Personal AI API",
    description="Authenticated personal context, node orchestration and task control plane.",
    version="0.2.0",
    lifespan=lifespan,
)

app.include_router(health_router, tags=["Health"])
app.include_router(auth_router, prefix="/v1", tags=["Authentication"])
app.include_router(nodes_router, prefix="/v1", tags=["Nodes"])
app.include_router(ssh_nodes_router, prefix="/v1", tags=["SSH nodes"])
app.include_router(tasks_router, prefix="/v1", tags=["Tasks"])
app.include_router(context_router, prefix="/v1", tags=["Context"])
app.include_router(cloud_router, prefix="/v1", tags=["Cloud"])
app.include_router(browser_router, prefix="/v1", tags=["Browser"])
app.include_router(gateway_router, prefix="/v1", tags=["Gateway"])


@app.get("/")
def root():
    return {
        "product": "coneale",
        "service": "personal-ai-api",
        "docs": "/docs",
        "health": "/health",
    }
