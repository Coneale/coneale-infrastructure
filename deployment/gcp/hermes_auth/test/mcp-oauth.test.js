import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { randomBytes } from 'node:crypto';
import {
  buildAuthorizationUrl,
  createPkceChallenge,
  discoverOAuthMetadata,
  exchangeCodeForTokens,
  parseWwwAuthenticateResourceMetadata,
  refreshOAuthTokens,
  registerDynamicClient,
} from '../src/mcp-oauth.js';
import { Registry } from '../src/mcp-registry.js';

test('discovers Monid-style protected resource and authorization server metadata with DCR and PKCE', async () => {
  const www = 'Bearer resource_metadata="https://mcp.monid.ai/.well-known/oauth-protected-resource/v1"';
  assert.equal(
    parseWwwAuthenticateResourceMetadata(www),
    'https://mcp.monid.ai/.well-known/oauth-protected-resource/v1'
  );

  const mockFetch = async (url, options = {}) => {
    if (url === 'https://mcp.monid.ai/.well-known/oauth-protected-resource/v1') {
      return {
        ok: true,
        status: 200,
        json: {
          resource: 'https://mcp.monid.ai/v1',
          authorization_servers: ['https://clerk.app.monid.ai'],
          scopes_supported: ['openid', 'profile', 'offline_access'],
        },
      };
    }
    if (url === 'https://clerk.app.monid.ai/.well-known/oauth-authorization-server') {
      return {
        ok: true,
        status: 200,
        json: {
          authorization_endpoint: 'https://clerk.app.monid.ai/oauth/authorize',
          token_endpoint: 'https://clerk.app.monid.ai/oauth/token',
          registration_endpoint: 'https://mcp.monid.ai/oauth/register',
          revocation_endpoint: 'https://clerk.app.monid.ai/oauth/token/revoke',
          code_challenge_methods_supported: ['S256'],
          token_endpoint_auth_methods_supported: ['none', 'client_secret_post'],
        },
      };
    }
    if (url === 'https://mcp.monid.ai/oauth/register' && options.method === 'POST') {
      return {
        ok: true,
        status: 201,
        json: { client_id: 'monid-dcr-client-1', token_endpoint_auth_method: 'none' },
      };
    }
    if (url === 'https://clerk.app.monid.ai/oauth/token' && options.method === 'POST') {
      const params = new URLSearchParams(options.body);
      if (params.get('grant_type') === 'authorization_code') {
        assert.equal(params.get('code'), 'auth-code-123');
        assert.ok(params.get('code_verifier'));
        return {
          ok: true,
          status: 200,
          json: { access_token: 'monid-access-1', refresh_token: 'monid-refresh-1', expires_in: 3600 },
        };
      }
      if (params.get('grant_type') === 'refresh_token') {
        return {
          ok: true,
          status: 200,
          json: { access_token: 'monid-access-2', refresh_token: 'monid-refresh-2', expires_in: 3600 },
        };
      }
    }
    throw new Error(`Unexpected fetch ${url}`);
  };

  const meta = await discoverOAuthMetadata('https://mcp.monid.ai/v1', www, mockFetch);
  assert.equal(meta.authorization_endpoint, 'https://clerk.app.monid.ai/oauth/authorize');
  const redirect = 'https://coneale.bchbenjamin.in/pi/auth/connections/oauth/callback';
  const client = await registerDynamicClient(meta, redirect, mockFetch);
  assert.equal(client.client_id, 'monid-dcr-client-1');

  const pkce = createPkceChallenge();
  const authUrl = new URL(buildAuthorizationUrl(meta, client, pkce, redirect));
  assert.equal(authUrl.searchParams.get('code_challenge_method'), 'S256');
  assert.equal(authUrl.searchParams.get('state'), pkce.state);

  const tokens = await exchangeCodeForTokens(meta, client, 'auth-code-123', pkce.codeVerifier, redirect, mockFetch);
  assert.equal(tokens.access_token, 'monid-access-1');
  const refreshed = await refreshOAuthTokens(meta, client, tokens.refresh_token, mockFetch);
  assert.equal(refreshed.access_token, 'monid-access-2');
});

test('central registry rejects duplicate URLs and migrates legacy connections', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'coneale-reg-'));
  try {
    const tools = [{ name: 'search_docs', description: 'Search', annotations: { readOnlyHint: true }, inputSchema: { type: 'object' } }];
    const transport = async (_url, _token, fn) => fn(async (method) => (method === 'tools/list' ? { tools } : { content: [] }));
    const reg = new Registry(join(dir, 'reg.enc'), randomBytes(32), transport);

    await reg.add({
      url: 'https://api.instabox.sh/mcp',
      token: 'ibk_test_token',
      tools: ['search_docs'],
      clients: ['oauth-chatgpt'],
      credential_clients: ['oauth-chatgpt'],
    });
    await assert.rejects(
      () => reg.add({
        url: 'https://api.instabox.sh/mcp/',
        token: 'ibk_test_token',
        tools: ['search_docs'],
        clients: ['oauth-chatgpt'],
      }),
      /already exists/
    );

    const mig = await reg.migrateNativeConnections(
      [
        { url: 'https://api.instabox.sh/mcp', name: 'instabox', tools: ['search_docs'] },
        { url: 'https://instabox.sh/docs/integrations/mcp', name: 'instabox-docs', tools: ['search_docs'] },
      ],
      ['oauth-chatgpt']
    );
    assert.equal(mig.skipped.length, 1);
    assert.equal(mig.migrated.length, 1);
    const list = await reg.adminList();
    assert.equal(list.length, 2);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
