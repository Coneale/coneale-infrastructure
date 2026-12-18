import base64
import json
import time
from urllib.error import URLError

import pytest

from personal_ai_api.auth import oauth_introspection as oauth


def setup_env(monkeypatch):
    monkeypatch.setenv("PAI_OAUTH_INTROSPECTION_URL", "http://100.86.220.83:18084/pi/token/introspection")
    monkeypatch.setenv("PAI_OAUTH_INTROSPECTION_ID", "pai-resource-server")
    monkeypatch.setenv("PAI_OAUTH_INTROSPECTION_SECRET", "fixture-secret")
    monkeypatch.setenv("PAI_OAUTH_ISSUER", "https://relay-gcp.bchbenjamin.in/pi")
    monkeypatch.setenv("PAI_OAUTH_AUDIENCE", "https://relay-gcp.bchbenjamin.in/pi/mcp/mcp")
    monkeypatch.setenv("PAI_OAUTH_OWNER_ID", "owner-fixture")


def test_oauth_token_introspection_maps_a_scoped_external_client(monkeypatch):
    setup_env(monkeypatch)
    observed_timeouts = []
    claims = {"active": True, "iss": "https://relay-gcp.bchbenjamin.in/pi",
              "aud": ["https://relay-gcp.bchbenjamin.in/pi/mcp/mcp"],
              "sub": "owner-fixture", "client_id": "https://chatgpt.com/oauth/client.json",
              "scope": "openid offline_access context:read nodes:read", "exp": int(time.time()) + 60}
    monkeypatch.setattr(oauth, "urlopen", lambda req, timeout: (observed_timeouts.append(timeout), _Response(claims))[1])
    result = oauth.introspect_oauth_token("opaque-token-01234567890123456789")
    assert result["client_type"] == "external-brain"
    assert result["user"] == "owner-fixture"
    assert result["scopes"] == {"context:read", "nodes:read"}
    assert observed_timeouts == [5.0]
    assert oauth.introspect_oauth_token("legacy.jwt.token")["scopes"] == {"context:read", "nodes:read"}
    assert oauth.introspect_oauth_token("bad\ntoken") is None
    assert oauth.introspect_oauth_token("") is None


def test_refuses_approval_admin_wrong_audience_expired_or_unknown_scope(monkeypatch):
    setup_env(monkeypatch)
    baseline = {"active": True, "iss": "https://relay-gcp.bchbenjamin.in/pi",
                "aud": "https://relay-gcp.bchbenjamin.in/pi/mcp/mcp", "sub": "owner-fixture",
                "client_id": "client", "scope": "nodes:read", "exp": int(time.time()) + 60}
    monkeypatch.setattr(oauth, "urlopen", lambda req, timeout: _Response(baseline))
    assert oauth.introspect_oauth_token("opaque-token-01234567890123456789")
    for change in [
        {"scope": "tasks:approve"}, {"scope": "nodes:admin"},
        {"scope": "bogus:admin"}, {"aud": "https://wrong.example"},
        {"exp": int(time.time()) - 1}, {"sub": "other-owner"},
        {"iss": "https://wrong.example"},
    ]:
        monkeypatch.setattr(oauth, "urlopen", lambda req, timeout, c=change: _Response({**baseline, **c}))
        assert oauth.introspect_oauth_token("opaque-token-01234567890123456789") is None


def test_rejects_non_tailnet_endpoint_and_returns_none(monkeypatch):
    setup_env(monkeypatch)
    monkeypatch.setenv("PAI_OAUTH_INTROSPECTION_URL", "http://169.254.169.254:18084/latest")
    assert oauth.introspect_oauth_token("opaque-token-01234567890123456789") is None


def test_unavailable_introspection_fails_closed(monkeypatch):
    setup_env(monkeypatch)
    def unavailable(_request, timeout):
        raise URLError("network unavailable")
    monkeypatch.setattr(oauth, "urlopen", unavailable)
    with pytest.raises(oauth.OAuthIntrospectionUnavailable):
        oauth.introspect_oauth_token("opaque-token-01234567890123456789")


class _Response:
    def __init__(self, data): self.data = json.dumps(data).encode()
    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def read(self, size=-1): return self.data[:size]


def test_introspection_cache_and_internal_invalidation(monkeypatch):
    from fastapi.testclient import TestClient
    from personal_ai_api.server.app import app

    setup_env(monkeypatch)
    monkeypatch.setenv("PAI_OAUTH_CACHE_SECONDS", "15")
    monkeypatch.setenv("PAI_OAUTH_CACHE_FORCE", "1")
    oauth.clear_introspection_cache()
    calls = 0

    def fake_urlopen(req, timeout):
        nonlocal calls
        calls += 1
        claims = {
            "active": True,
            "iss": "https://relay-gcp.bchbenjamin.in/pi",
            "aud": ["https://relay-gcp.bchbenjamin.in/pi/mcp/mcp"],
            "sub": "owner-fixture",
            "client_id": "https://chatgpt.com/oauth/client.json",
            "scope": "context:read",
            "exp": int(time.time()) + 60,
        }
        return _Response(claims)

    monkeypatch.setattr(oauth, "urlopen", fake_urlopen)
    try:
        tok = "cached-opaque-token-01234567890123456789"
        first = oauth.introspect_oauth_token(tok)
        second = oauth.introspect_oauth_token(tok)
        assert first == second
        assert calls == 1

        with TestClient(app) as client:
            assert client.post("/v1/auth/internal/cache-invalidate").status_code == 401
            bad = base64.b64encode(b"pai-resource-server:wrong").decode()
            assert client.post("/v1/auth/internal/cache-invalidate", headers={"Authorization": f"Basic {bad}"}).status_code == 401
            good = base64.b64encode(b"pai-resource-server:fixture-secret").decode()
            ok = client.post("/v1/auth/internal/cache-invalidate", headers={"Authorization": f"Basic {good}"})
            assert ok.status_code == 200

        oauth.introspect_oauth_token(tok)
        assert calls == 2
    finally:
        oauth.clear_introspection_cache()


def test_singleflight_coalescing_and_revocation_epoch_guard(monkeypatch):
    import threading

    setup_env(monkeypatch)
    monkeypatch.setenv("PAI_OAUTH_CACHE_SECONDS", "15")
    monkeypatch.setenv("PAI_OAUTH_CACHE_FORCE", "1")
    oauth.clear_introspection_cache()
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    counter_lock = threading.Lock()

    def slow_urlopen(req, timeout):
        nonlocal calls
        with counter_lock:
            calls += 1
            call_num = calls
        entered.set()
        if call_num == 1:
            assert release.wait(timeout=3.0)
        return _Response(
            {
                "active": True,
                "iss": "https://relay-gcp.bchbenjamin.in/pi",
                "aud": ["https://relay-gcp.bchbenjamin.in/pi/mcp/mcp"],
                "sub": "owner-fixture",
                "client_id": "https://chatgpt.com/oauth/client.json",
                "scope": "context:read",
                "exp": int(time.time()) + 60,
            }
        )

    monkeypatch.setattr(oauth, "urlopen", slow_urlopen)
    try:
        tok_sf = "singleflight-opaque-token-0123456789"
        results = []

        def worker():
            results.append(oauth.introspect_oauth_token(tok_sf))

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        assert entered.wait(timeout=2.0)
        t2.start()
        time.sleep(0.05)
        release.set()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        assert len(results) == 2 and results[0] == results[1]
        assert calls == 1

        # Mid-flight revocation: clear_introspection_cache bumps epoch so the
        # completed in-flight lookup must not repopulate the cache.
        entered.clear()
        release.clear()
        tok_rev = "inflight-revoked-token-0123456789"
        res_rev = []
        t3 = threading.Thread(target=lambda: res_rev.append(oauth.introspect_oauth_token(tok_rev)))
        t3.start()
        assert entered.wait(timeout=2.0)
        oauth.clear_introspection_cache()
        release.set()
        t3.join(timeout=3.0)
        assert len(res_rev) == 1 and res_rev[0]["user"] == "owner-fixture"
        # Next call must NOT read stale entry from cache; it re-introspects upstream.
        oauth.introspect_oauth_token(tok_rev)
        assert calls == 3
    finally:
        oauth.clear_introspection_cache()


def test_oauth_introspection_accepts_all_15_public_select_all_scopes(monkeypatch):
    setup_env(monkeypatch)
    oauth.clear_introspection_cache()
    select_all_scopes = (
        "context:read context:write nodes:read files:read files:write "
        "terminal:execute services:manage deploy:execute sessions:read "
        "box:read box:execute beeper:read beeper:write "
        "integrations:read integrations:write"
    )
    monkeypatch.setattr(
        oauth,
        "urlopen",
        lambda req, timeout: _Response(
            {
                "active": True,
                "iss": "https://relay-gcp.bchbenjamin.in/pi",
                "aud": ["https://relay-gcp.bchbenjamin.in/pi/mcp/mcp"],
                "sub": "owner-fixture",
                "client_id": "https://chatgpt.com/oauth/client.json",
                "scope": select_all_scopes,
                "exp": int(time.time()) + 60,
            }
        ),
    )
    res = oauth.introspect_oauth_token("select-all-15-scopes-token-0123456789")
    assert res is not None
    assert res["scopes"] == set(select_all_scopes.split())
    assert "integrations:read" in res["scopes"] and "integrations:write" in res["scopes"]
