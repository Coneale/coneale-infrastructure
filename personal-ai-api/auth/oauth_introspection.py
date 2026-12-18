"""Private OAuth token introspection for tokens issued by Hermes central auth.

Legacy Personal AI bearer tokens are validated first and remain unchanged.
OAuth tokens are opaque to the control plane: it asks the trusted GCP issuer over
Tailscale and fails closed if issuer, audience, owner or scopes do not match.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import threading
import time
from urllib.parse import quote
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from control_plane.authorization.scopes import EXTERNAL_BRAIN_FORBIDDEN_SCOPES, ALL_SCOPES

_DEFAULT_CACHE_TTL_SECONDS = 15.0
_MAX_CACHE_ENTRIES = 512
_DEFAULT_URLOPEN = urlopen
_CACHE_LOCK = threading.Lock()
_CACHE_EPOCH = 0
_INTROSPECTION_CACHE: dict[tuple[str, str, str, str, str], tuple[float, dict]] = {}
_INFLIGHT: dict[tuple[str, str, str, str, str], "_InflightIntrospection"] = {}


class _InflightIntrospection:
    """Coalesces concurrent cold introspection lookups for the same cache key."""

    def __init__(self, epoch: int) -> None:
        self.epoch = epoch
        self.done = threading.Event()
        self.result: dict | None = None
        self.exc: Exception | None = None


def clear_introspection_cache() -> None:
    """Clear cached OAuth introspection results and invalidate in-flight stores."""
    global _CACHE_EPOCH
    with _CACHE_LOCK:
        _CACHE_EPOCH += 1
        _INTROSPECTION_CACHE.clear()


class OAuthIntrospectionUnavailable(Exception):
    """The trusted central issuer could not be reached safely."""


def _configured() -> tuple[str, str, str] | None:
    url = os.environ.get("PAI_OAUTH_INTROSPECTION_URL", "")
    client_id = os.environ.get("PAI_OAUTH_INTROSPECTION_ID", "")
    secret = os.environ.get("PAI_OAUTH_INTROSPECTION_SECRET", "")
    if not (url and client_id and secret):
        return None
    parsed = urlsplit(url)
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        return None
    # The introspection endpoint must be reached on the authenticated tailnet,
    # never through arbitrary user-controlled URLs or the public ingress.
    if parsed.scheme != "http" or address not in ipaddress.ip_network("100.64.0.0/10") or parsed.port != 18084 or parsed.path != '/pi/token/introspection':
        return None
    return url, client_id, secret


def introspect_oauth_token(token: str) -> dict | None:
    config = _configured()
    if (
        not config or not isinstance(token, str) or not token
        or len(token) > 8192 or any(ord(char) < 0x21 or ord(char) > 0x7e for char in token)
    ):
        return None
    url, client_id, secret = config
    expected_issuer = os.environ.get("PAI_OAUTH_ISSUER")
    expected_audience = os.environ.get("PAI_OAUTH_AUDIENCE")
    owner_id = os.environ.get("PAI_OAUTH_OWNER_ID")
    if not expected_issuer or not expected_audience or not owner_id:
        return None
    try:
        cache_ttl = max(0.0, float(os.environ.get("PAI_OAUTH_CACHE_SECONDS", str(_DEFAULT_CACHE_TTL_SECONDS))))
    except ValueError:
        cache_ttl = _DEFAULT_CACHE_TTL_SECONDS
    use_cache = cache_ttl > 0 and (
        urlopen is _DEFAULT_URLOPEN or os.environ.get("PAI_OAUTH_CACHE_FORCE") == "1"
    )
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (token_hash, url, expected_issuer, expected_audience, owner_id)
    now_mono = time.monotonic()
    inflight: _InflightIntrospection | None = None
    is_leader = False
    if use_cache:
        with _CACHE_LOCK:
            cached = _INTROSPECTION_CACHE.get(cache_key)
            if cached is not None:
                expires_mono, payload = cached
                if now_mono < expires_mono and int(payload.get("_exp", 0)) > int(time.time()):
                    return {k: (set(v) if k == "scopes" else v) for k, v in payload.items() if k != "_exp"}
                _INTROSPECTION_CACHE.pop(cache_key, None)
            existing_inflight = _INFLIGHT.get(cache_key)
            if existing_inflight is not None:
                inflight = existing_inflight
            else:
                inflight = _InflightIntrospection(_CACHE_EPOCH)
                _INFLIGHT[cache_key] = inflight
                is_leader = True
        if not is_leader and inflight is not None:
            inflight.done.wait(timeout=6.0)
            if inflight.exc is not None:
                raise inflight.exc
            if inflight.result is None:
                return None
            return {k: (set(v) if k == "scopes" else v) for k, v in inflight.result.items()}

    basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode("ascii")
    request = Request(
        url,
        data=("token=" + quote(token, safe="")).encode("ascii"),
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        try:
            # Oracle's auth service may have a cold database connection after idle
            # periods. A two-second deadline caused occasional false 503s for valid
            # OAuth clients; keep this bounded while allowing that initialization.
            with urlopen(request, timeout=5.0) as response:
                raw = response.read(16385)
                if len(raw) > 16384:
                    result = None
                    data = None
                else:
                    data = json.loads(raw)
        except HTTPError as exc:
            if exc.code in (400, 401, 403):
                data = None
            else:
                raise OAuthIntrospectionUnavailable from exc
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise OAuthIntrospectionUnavailable from exc

        result = None
        exp_ts = 0
        if isinstance(data, dict):
            audiences = data.get("aud")
            if isinstance(audiences, str):
                audiences = [audiences]
            if (
                data.get("active") is True
                and data.get("iss") == expected_issuer
                and expected_audience in (audiences or [])
                and data.get("sub") == owner_id
                and data.get("client_id")
            ):
                try:
                    exp_ts = int(data.get("exp", 0))
                except (TypeError, ValueError):
                    exp_ts = 0
                if exp_ts > int(time.time()):
                    scopes = set(str(data.get("scope", "")).split())
                    scopes.discard("openid")
                    scopes.discard("offline_access")
                    if scopes.issubset(ALL_SCOPES) and not (scopes & EXTERNAL_BRAIN_FORBIDDEN_SCOPES):
                        stable_client_id = "oauth-" + hashlib.sha256(data["client_id"].encode()).hexdigest()[:24]
                        result = {
                            "client_id": stable_client_id,
                            "client_type": "external-brain",
                            "user": owner_id,
                            "scopes": scopes,
                            "oauth_issuer": expected_issuer,
                        }
        if result is not None and use_cache and inflight is not None:
            ttl = min(cache_ttl, float(max(0, exp_ts - int(time.time()))))
            if ttl > 0:
                with _CACHE_LOCK:
                    if _CACHE_EPOCH == inflight.epoch:
                        if len(_INTROSPECTION_CACHE) >= _MAX_CACHE_ENTRIES:
                            _INTROSPECTION_CACHE.pop(next(iter(_INTROSPECTION_CACHE)))
                        _INTROSPECTION_CACHE[cache_key] = (
                            time.monotonic() + ttl,
                            {**result, "scopes": set(result["scopes"]), "_exp": exp_ts},
                        )
        if is_leader and inflight is not None:
            inflight.result = {k: (set(v) if k == "scopes" else v) for k, v in result.items()} if result is not None else None
        return result
    except Exception as exc:
        if is_leader and inflight is not None:
            inflight.exc = exc
        raise
    finally:
        if is_leader and inflight is not None:
            with _CACHE_LOCK:
                if _INFLIGHT.get(cache_key) is inflight:
                    _INFLIGHT.pop(cache_key, None)
            inflight.done.set()
