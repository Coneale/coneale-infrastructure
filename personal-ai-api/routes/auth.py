"""Client identity introspection endpoint for authenticated adapters."""

import hmac
import os

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from ..auth.middleware import get_current_client
from ..auth.oauth_introspection import clear_introspection_cache

router = APIRouter()
basic_security = HTTPBasic(auto_error=False)


@router.get("/auth/me")
def whoami(client: dict = Depends(get_current_client)):
    return {
        "client_id": client["client_id"],
        "client_type": client["client_type"],
        "user": client["user"],
        "scopes": sorted(client["scopes"]),
    }


@router.post("/auth/internal/cache-invalidate")
def invalidate_oauth_cache(
    request: Request,
    credentials: HTTPBasicCredentials | None = Depends(basic_security),
):
    expected_id = os.environ.get("PAI_OAUTH_INTROSPECTION_ID", "")
    expected_secret = os.environ.get("PAI_OAUTH_INTROSPECTION_SECRET", "")
    if not (expected_id and expected_secret):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Internal introspection cache is not configured")
    if credentials is None or not (
        hmac.compare_digest(credentials.username, expected_id)
        and hmac.compare_digest(credentials.password, expected_secret)
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid internal credentials")
    if request.client and request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Loopback access only")
    clear_introspection_cache()
    return {"status": "cleared"}
