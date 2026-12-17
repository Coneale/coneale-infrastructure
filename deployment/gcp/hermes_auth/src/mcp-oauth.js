import { createHash, randomBytes } from 'node:crypto';
import { endpoint } from './mcp-upstream.js';

function base64Url(buf) {
  return buf.toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

export function createPkceChallenge() {
  const codeVerifier = base64Url(randomBytes(48));
  const codeChallenge = base64Url(createHash('sha256').update(codeVerifier).digest());
  const state = randomBytes(24).toString('hex');
  return { state, codeVerifier, codeChallenge };
}

export function parseWwwAuthenticateResourceMetadata(header) {
  if (typeof header !== 'string' || !header) return null;
  const match = /resource_metadata="([^"]+)"/i.exec(header);
  if (!match) return null;
  try {
    return endpoint(match[1]).href;
  } catch {
    return null;
  }
}

async function defaultFetchJson(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(url, {
      ...options,
      redirect: 'error',
      signal: controller.signal,
      headers: {
        accept: 'application/json',
        ...(options.headers || {}),
      },
    });
    const text = await res.text();
    let json = null;
    try { json = text ? JSON.parse(text) : {}; } catch {}
    return { status: res.status, ok: res.ok, json };
  } finally {
    clearTimeout(timer);
  }
}

export async function discoverOAuthMetadata(mcpUrl, wwwAuthHeader = '', fetchJson = defaultFetchJson) {
  const target = endpoint(mcpUrl);
  const candidates = [];
  const hinted = parseWwwAuthenticateResourceMetadata(wwwAuthHeader);
  if (hinted) candidates.push(hinted);
  const cleanPath = target.pathname === '/' ? '' : target.pathname.replace(/\/+$/, '');
  if (cleanPath) {
    candidates.push(`${target.origin}/.well-known/oauth-protected-resource${cleanPath}`);
  }
  candidates.push(`${target.origin}/.well-known/oauth-protected-resource`);

  let protectedMeta = null;
  for (const candidate of [...new Set(candidates)]) {
    try {
      const res = await fetchJson(candidate);
      if (res.ok && res.json && Array.isArray(res.json.authorization_servers) && res.json.authorization_servers.length) {
        protectedMeta = res.json;
        break;
      }
    } catch {}
  }

  let authServerBase = null;
  if (protectedMeta) {
    authServerBase = endpoint(String(protectedMeta.authorization_servers[0])).href.replace(/\/+$/, '');
  } else {
    authServerBase = target.origin;
  }

  const authOrigin = new URL(authServerBase).origin;
  const asCandidates = [
    `${authServerBase}/.well-known/oauth-authorization-server`,
    `${authOrigin}/.well-known/oauth-authorization-server`,
    `${authServerBase}/.well-known/openid-configuration`,
  ];
  let asMeta = null;
  for (const candidate of [...new Set(asCandidates)]) {
    try {
      const res = await fetchJson(candidate);
      if (res.ok && res.json?.authorization_endpoint && res.json?.token_endpoint) {
        asMeta = res.json;
        break;
      }
    } catch {}
  }
  if (!asMeta) {
    throw Error('OAuth authorization server metadata unavailable');
  }
  const authorizationEndpoint = endpoint(asMeta.authorization_endpoint).href;
  const tokenEndpoint = endpoint(asMeta.token_endpoint).href;
  const registrationEndpoint = asMeta.registration_endpoint ? endpoint(asMeta.registration_endpoint).href : null;
  const revocationEndpoint = asMeta.revocation_endpoint ? endpoint(asMeta.revocation_endpoint).href : null;
  const pkceMethods = Array.isArray(asMeta.code_challenge_methods_supported) ? asMeta.code_challenge_methods_supported : ['S256'];
  if (!pkceMethods.includes('S256')) {
    throw Error('Provider does not advertise S256 PKCE support');
  }
  return {
    resource: protectedMeta?.resource || target.href,
    authorization_server: authServerBase,
    authorization_endpoint: authorizationEndpoint,
    token_endpoint: tokenEndpoint,
    registration_endpoint: registrationEndpoint,
    revocation_endpoint: revocationEndpoint,
    scopes_supported: Array.isArray(protectedMeta?.scopes_supported)
      ? protectedMeta.scopes_supported
      : (Array.isArray(asMeta.scopes_supported) ? asMeta.scopes_supported : []),
    token_endpoint_auth_methods_supported: Array.isArray(asMeta.token_endpoint_auth_methods_supported)
      ? asMeta.token_endpoint_auth_methods_supported
      : ['none'],
  };
}

export async function registerDynamicClient(meta, redirectUri, fetchJson = defaultFetchJson) {
  if (!meta.registration_endpoint) {
    throw Error('Provider does not expose a dynamic client registration endpoint');
  }
  const supported = meta.token_endpoint_auth_methods_supported || ['none'];
  const authMethod = supported.includes('none') ? 'none' : (supported.includes('client_secret_post') ? 'client_secret_post' : 'client_secret_basic');
  const res = await fetchJson(meta.registration_endpoint, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      client_name: 'Coneale Control Plane',
      redirect_uris: [redirectUri],
      grant_types: ['authorization_code', 'refresh_token'],
      response_types: ['code'],
      token_endpoint_auth_method: authMethod,
    }),
  });
  if (!res.ok || !res.json?.client_id) {
    throw Error('Dynamic client registration failed');
  }
  return {
    client_id: String(res.json.client_id),
    client_secret: res.json.client_secret ? String(res.json.client_secret) : null,
    token_endpoint_auth_method: String(res.json.token_endpoint_auth_method || authMethod),
  };
}

export function buildAuthorizationUrl(meta, client, pkce, redirectUri) {
  const url = new URL(meta.authorization_endpoint);
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', client.client_id);
  url.searchParams.set('redirect_uri', redirectUri);
  url.searchParams.set('code_challenge', pkce.codeChallenge);
  url.searchParams.set('code_challenge_method', 'S256');
  url.searchParams.set('state', pkce.state);
  if (meta.resource) url.searchParams.set('resource', meta.resource);
  if (Array.isArray(meta.scopes_supported) && meta.scopes_supported.length) {
    url.searchParams.set('scope', meta.scopes_supported.slice(0, 12).join(' '));
  }
  return url.href;
}

function tokenRequestHeadersAndBody(params, client) {
  const form = new URLSearchParams(params);
  const headers = { 'content-type': 'application/x-www-form-urlencoded' };
  if (client.client_secret && client.token_endpoint_auth_method === 'client_secret_basic') {
    const basic = Buffer.from(`${client.client_id}:${client.client_secret}`).toString('base64');
    headers.authorization = `Basic ${basic}`;
  } else {
    form.set('client_id', client.client_id);
    if (client.client_secret) form.set('client_secret', client.client_secret);
  }
  return { headers, body: form.toString() };
}

export async function exchangeCodeForTokens(meta, client, code, codeVerifier, redirectUri, fetchJson = defaultFetchJson) {
  const { headers, body } = tokenRequestHeadersAndBody({
    grant_type: 'authorization_code',
    code,
    redirect_uri: redirectUri,
    code_verifier: codeVerifier,
    ...(meta.resource ? { resource: meta.resource } : {}),
  }, client);
  const res = await fetchJson(meta.token_endpoint, { method: 'POST', headers, body });
  if (!res.ok || !res.json?.access_token) {
    throw Error('OAuth token exchange failed');
  }
  const expiresIn = Number(res.json.expires_in);
  return {
    access_token: String(res.json.access_token),
    refresh_token: res.json.refresh_token ? String(res.json.refresh_token) : null,
    scope: res.json.scope ? String(res.json.scope) : null,
    expires_at: Number.isFinite(expiresIn) && expiresIn > 0 ? Date.now() + expiresIn * 1000 : null,
  };
}

export async function refreshOAuthTokens(meta, client, refreshToken, fetchJson = defaultFetchJson) {
  const { headers, body } = tokenRequestHeadersAndBody({
    grant_type: 'refresh_token',
    refresh_token: refreshToken,
    ...(meta.resource ? { resource: meta.resource } : {}),
  }, client);
  const res = await fetchJson(meta.token_endpoint, { method: 'POST', headers, body });
  if (!res.ok || !res.json?.access_token) {
    throw Error('OAuth token refresh failed');
  }
  const expiresIn = Number(res.json.expires_in);
  return {
    access_token: String(res.json.access_token),
    refresh_token: res.json.refresh_token ? String(res.json.refresh_token) : refreshToken,
    scope: res.json.scope ? String(res.json.scope) : null,
    expires_at: Number.isFinite(expiresIn) && expiresIn > 0 ? Date.now() + expiresIn * 1000 : null,
  };
}

export async function revokeOAuthToken(meta, client, token, fetchJson = defaultFetchJson) {
  if (!meta?.revocation_endpoint || !token) return false;
  const { headers, body } = tokenRequestHeadersAndBody({ token }, client);
  try {
    const res = await fetchJson(meta.revocation_endpoint, { method: 'POST', headers, body });
    return res.ok;
  } catch {
    return false;
  }
}
