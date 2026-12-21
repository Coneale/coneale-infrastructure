import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from personal_ai_api.routes import gateway
from personal_ai_api.auth.middleware import get_current_client


def test_gateway_status_is_authenticated_and_scoped(tmp_path, monkeypatch):
    app = FastAPI(); app.include_router(gateway.router,prefix='/v1')
    client = TestClient(app)
    assert client.get('/v1/gateway/status').status_code==401
    app.dependency_overrides[get_current_client]=lambda:{'scopes':set()}
    assert client.get('/v1/gateway/status').status_code==403
    app.dependency_overrides[get_current_client]=lambda:{'scopes':{'nodes:read'}}
    monkeypatch.setenv('PAI_GATEWAY_RELEASE_ROOT',str(tmp_path))
    async def no_backend(): return False
    monkeypatch.setattr(gateway,'local_gateway_health',no_backend)
    result=client.get('/v1/gateway/status').json()
    assert result['health']=='unavailable' and result['installed_release'] is None
    assert result['inference_acceptance']=='not_probed'
    (tmp_path/'release.json').write_text(json.dumps({'commit':'a'*40,'version':'fixture','run_id':'123','secret':'not-public'}))
    result=client.get('/v1/gateway/status').json()
    assert result['installed_release']['source_revision']=='a'*40
    assert 'secret' not in json.dumps(result)
    assert result['release_verification']=='not_performed_by_status_endpoint'
