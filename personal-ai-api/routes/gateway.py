"""Read-only platform status for the independently deployed Coneale Gateway."""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import httpx
from fastapi import APIRouter, Depends
from ..auth.middleware import require_scope

router = APIRouter()

async def local_gateway_health():
    try:
        async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
            response = await client.get('http://127.0.0.1:18102/health')
            return response.status_code == 200
    except httpx.HTTPError:
        return False


def release_metadata():
    # Configuration is operator-owned; never accept paths/URLs from API input.
    path = Path(os.getenv('PAI_GATEWAY_RELEASE_ROOT','/opt/ai-gateway/current')) / 'release.json'
    try:
        with path.open('rb') as stream: raw = stream.read(16385)
        if len(raw)>16384: return None
        data = json.loads(raw)
        if not isinstance(data, dict): return None
        sha = data.get('commit','')
        if not isinstance(sha,str) or not re.fullmatch('[a-f0-9]{40}',sha): return None
        return {'source_revision':sha,'upstream_version':str(data.get('version',''))[:64],'signing_run':str(data.get('run_id',''))[:32]}
    except (OSError,ValueError,TypeError):
        return None


@router.get('/gateway/status')
async def gateway_status(client: dict = Depends(require_scope('nodes:read'))):
    release = release_metadata()
    healthy = await local_gateway_health()
    return {'product':'Coneale Gateway','component':'gateway','host_role':'oracle',
            'installed_release':release,'health':'responding' if healthy else 'unavailable',
            'inference_acceptance':'not_probed','release_verification':'not_performed_by_status_endpoint',
            'settings_path':'/pi/auth/settings/gateway',
            'public_api_origin':'https://ai.bchbenjamin.in'}
