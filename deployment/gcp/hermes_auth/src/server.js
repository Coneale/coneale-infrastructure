import {sshNodePanel} from './ssh-node-ui.js';
import Koa from 'koa';
import {managedNodePanel} from './managed-node-ui.js';
import {renderGatewaySettings, gatewaySections} from './gateway-settings.js';
import {gatewayManagement, gatewayForm} from './gateway-client.js';
import { Registry, broker, resolveDestination } from './mcp-registry.js';
import {
  buildAuthorizationUrl,
  createPkceChallenge,
  discoverOAuthMetadata,
  exchangeCodeForTokens,
  registerDynamicClient,
} from './mcp-oauth.js';
import {nativeRequest,nativeForm,callbackRequest,renderNative,startNativeConnection} from './native-mcp-admin.js';
import { ApprovalBridge, validTask, validIntent, taskDigest, approvalPath } from './approval-bridge.js';
import { SameBotRelay } from './same-bot-relay.js';
import { initializeSameBotRelay } from './same-bot-startup.js';
import Router from '@koa/router';
import bodyParser from 'koa-bodyparser';
import mount from 'koa-mount';
import { errors } from 'oidc-provider';
import Provider, { interactionPolicy } from 'oidc-provider';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { readFile, statfs } from 'node:fs/promises';
import { availableParallelism, loadavg } from 'node:os';
import { renderInteraction, loginBody, consentBody, escapeHtml } from './interaction-ui.js';
import { createPgAdapter, getPool, audit } from './pg-adapter.js';
import { authenticateOwner, recordOwnerLogin, requestId, setAuthDatabaseForTests } from './owner-auth.js';
import { OWNER_SESSION_MS, ownerSessionExpiry, isOwnerSessionActive } from './owner-session.js';
import { selectedConsentScopes, MCP_RESOURCE, OIDC_SCOPES, PUBLIC_SCOPES, PORTFOLIO_SCOPES, portfolioClients, resourceScopesFor, consentRequest, canIntrospect, supportedClientIdDocument, supportedChatGptCimdClient } from './policy.js';

const REQUIRED = ['OIDC_ISSUER','OIDC_RESOURCE','OIDC_COOKIE_KEY','PAI_OAUTH_INTROSPECTION_ID','PAI_OAUTH_INTROSPECTION_SECRET','HERMES_AUTH_DATABASE_URL','HERMES_OWNER_USER_ID','HERMES_OWNER_EMAIL','HERMES_PASSWORD_HASH','HERMES_TOTP_SECRET'];
for (const key of REQUIRED) if (!process.env[key]) throw new Error(`Missing required environment variable: ${key}`);
const issuer = new URL(process.env.OIDC_ISSUER).toString().replace(/\/$/, '');
const resource = process.env.OIDC_RESOURCE;
if (resource !== MCP_RESOURCE) throw new Error('OIDC_RESOURCE must exactly match the registered Hermes MCP URI');
if (new URL(issuer).pathname !== '/pi') throw new Error('OIDC_ISSUER must use the verified /pi issuer path');
const keyset = JSON.parse(await readFile(process.env.OIDC_JWKS_FILE || '/var/lib/hermes-auth/oidc-jwks.json','utf8'));
if (!Array.isArray(keyset.keys) || !keyset.keys.some((key) => key.d && key.use === 'sig')) throw new Error('OIDC signing keyset is invalid');
const testMode = process.env.NODE_ENV === 'test';
// This in-memory replay fixture is used only in NODE_ENV=test. Production
// continues to use the existing atomic PostgreSQL TOTP replay check.
const fixtureTotpCounters=new Map();
const db = testMode ? {
  query: async (sql,params=[]) => {
    if(sql.includes('hermes_auth_limits'))return {rows:[{attempts:1}],rowCount:1};
    if(sql.includes('INSERT INTO hermes_totp_replay')){
      const [owner,counter]=params;
      if((fixtureTotpCounters.get(owner)??-1)>=counter)return {rows:[],rowCount:0};
      fixtureTotpCounters.set(owner,counter);return {rows:[{owner_id:owner}],rowCount:1};
    }
    return {rows:[],rowCount:0};
  },
} : getPool(process.env.HERMES_AUTH_DATABASE_URL);
if (testMode) setAuthDatabaseForTests(db);

const internalClientId = process.env.PAI_OAUTH_INTROSPECTION_ID;
const internalClientSecret = process.env.PAI_OAUTH_INTROSPECTION_SECRET;
const introspectionClient = {
  client_id: internalClientId,
  client_secret: internalClientSecret,
  token_endpoint_auth_method: 'client_secret_basic',
  grant_types: [],
  response_types: [],
  redirect_uris: [],
};
import { ACCESS_SECONDS, MAX_GRANT_SECONDS, DEFAULT_GRANT_SECONDS, DURATIONS, duration, listGrants, setGrantPolicy, sessionBinding } from './grant-control.js';
const trustedPersistentClient = client => supportedChatGptCimdClient(client) || (testMode && client.clientId === 'oauth-test-client');
const portfolio=portfolioClients(process.env),portfolioEnabled=portfolio.length>0,allScopes=portfolioEnabled?[...OIDC_SCOPES,...PORTFOLIO_SCOPES]:OIDC_SCOPES;
const basePolicy = interactionPolicy.base();
const provider = new Provider(issuer, {
  ...(testMode ? {} : { adapter: createPgAdapter(process.env.HERMES_AUTH_DATABASE_URL) }),
  clients: [introspectionClient, ...portfolio, ...(testMode ? [{ client_id: 'oauth-test-client', client_name: 'OAuth test client', token_endpoint_auth_method: 'none', grant_types: ['authorization_code','refresh_token'], response_types: ['code'], redirect_uris: ['https://chatgpt.com/connector_platform_oauth_redirect'] }] : [])],
  clientAuthMethods: ['none','client_secret_basic','private_key_jwt'],
  clientDefaults: { token_endpoint_auth_method: 'none', grant_types: ['authorization_code','refresh_token'], response_types: ['code'] },
  jwks: keyset,
  scopes: allScopes,
  claims: { openid: ['sub'] },
  subjectTypes: ['public'],
  pkce: { required: () => true },
  rotateRefreshToken: true,
  expiresWithSession: async (ctx, source) => {
    const grant=source.grantId ? await provider.Grant.find(source.grantId) : undefined;
    const denied=String(grant?.getRejectedOIDCScope?.() || '').split(' ').includes('offline_access');
    return denied || sessionBinding(ctx.oidc.client, source, trustedPersistentClient);
  },
  issueRefreshToken: async (_ctx, client, source) => {
    if (!client.grantTypeAllowed('refresh_token')) return false;
    if (!source.grantId) return false;
    const grant = await provider.Grant.find(source.grantId);
    if (!grant || String(grant.getRejectedOIDCScope?.() || '').split(' ').includes('offline_access')) return false;
    if (source.scopes.has('offline_access')) return true;
    if (trustedPersistentClient(client)) return true;
    return String(grant?.getOIDCScope?.() || '').split(/\s+/).includes('offline_access');
  },
  ttl: { AccessToken: ACCESS_SECONDS, AuthorizationCode: 180, IdToken: 300, RefreshToken: MAX_GRANT_SECONDS, Session: 60 * 60 * 12, Grant: MAX_GRANT_SECONDS },
  cookies: { keys: [process.env.OIDC_COOKIE_KEY], short: { secure: true, sameSite: 'lax' }, long: { secure: true, sameSite: 'lax' } },
  interactions: { policy: basePolicy, url: (_ctx, interaction) => `${issuer}/auth/interaction/${interaction.uid}` },
  findAccount: async (_ctx, accountId) => accountId === process.env.HERMES_OWNER_USER_ID ? {
    accountId,
    async claims() { return { sub: accountId }; },
  } : undefined,
  features: {
    devInteractions: { enabled: false },
    clientCredentials: { enabled: false },
    deviceFlow: { enabled: false },
    introspection: { enabled: true, allowedPolicy: (_ctx, client, token) => canIntrospect(client.clientId,token,internalClientId,portfolioEnabled) },
    revocation: { enabled: true },
    resourceIndicators: {
      enabled: true,
      defaultResource: async (_ctx, _client, oneOf) => oneOf?.length === 1 ? oneOf[0] : undefined,
      getResourceServerInfo: async (_ctx, requestedResource, client) => {
        const scopes=resourceScopesFor(client.clientId,requestedResource,portfolioEnabled);
        if (!scopes || client.clientId === internalClientId) throw new errors.InvalidTarget('Unsupported resource');
        return { scope: scopes.join(' '), audience: requestedResource, accessTokenTTL: ACCESS_SECONDS, accessTokenFormat: 'opaque' };
      },
    },
    clientIdMetadataDocument: {
      enabled: true,
      ack: 'draft-03',
      allowFetch: async (_ctx, clientId) => supportedClientIdDocument(clientId),
      allowClient: async (_ctx, client) => supportedChatGptCimdClient(client),
    },
    pushedAuthorizationRequests: { enabled: false },
  },
  discovery: {
    authorization_response_iss_parameter_supported: true,
    code_challenge_methods_supported: ['S256'],
    client_id_metadata_document_supported: true,
    token_endpoint_auth_methods_supported: ['none','private_key_jwt','client_secret_basic'],
  },
  extraTokenClaims: async (ctx) => ({ resource: ctx.oidc.entities?.ResourceServer?.audience || resource }),
});

async function invalidateApiIntrospectionCache() {
  const url = testMode ? process.env.PAI_TEST_INVALIDATE_URL : 'http://127.0.0.1:8000/v1/auth/internal/cache-invalidate';
  if (!url || !internalClientId || !internalClientSecret) return { ok: true, skipped: true, attempts: 0 };
  const retryDelaysMs = [0, 150, 400];
  let lastStatus = null;
  let lastError = null;
  for (let attempt = 0; attempt < retryDelaysMs.length; attempt += 1) {
    if (retryDelaysMs[attempt] > 0) {
      await new Promise((resolve) => setTimeout(resolve, retryDelaysMs[attempt]));
    }
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: {
          authorization: 'Basic ' + Buffer.from(internalClientId + ':' + internalClientSecret).toString('base64'),
        },
        redirect: 'error',
        signal: AbortSignal.timeout(1500),
      });
      if (res.ok) {
        return { ok: true, status: res.status, attempts: attempt + 1 };
      }
      lastStatus = res.status;
      lastError = 'http_' + res.status;
    } catch (err) {
      lastStatus = null;
      lastError = err?.name || 'Error';
    }
  }
  console.error(JSON.stringify({
    event: 'oauth_cache_invalidate_failed',
    status: lastStatus,
    error: lastError,
    attempts: retryDelaysMs.length,
  }));
  return { ok: false, status: lastStatus, error: lastError, attempts: retryDelaysMs.length };
}
provider.on('authorization.success', async (ctx) => {
  const clientId = ctx.oidc.client?.clientId;
  await audit(db, 'authorization_success', ctx.oidc.session?.accountId, clientId, 'success', requestId(ctx));
});
provider.on('grant.revoked', async (ctx) => {
  await invalidateApiIntrospectionCache();
  await audit(db, 'grant_revoked', ctx.oidc.session?.accountId, ctx.oidc.client?.clientId, 'success', requestId(ctx));
});
provider.on('server_error', (ctx, error) => {
  console.error(JSON.stringify({ event: 'oauth_server_error', request_id: requestId(ctx), error: error?.name || 'Error' }));
});

provider.proxy = true;
provider.keys = [process.env.OIDC_COOKIE_KEY];
const app = new Koa();
app.proxy = true;
app.keys = [process.env.OIDC_COOKIE_KEY];
// Record only the outcome of the browser handoff and token exchange. Never
// record authorization codes, state, assertions, tokens, URL query or cookies.
app.use(async (ctx, next) => {
  const path = ctx.path;
  const method = ctx.method;
  const candidate = path === '/pi/auth' || path.startsWith('/pi/auth/') || (path === '/pi/token' && method === 'POST');
  if (candidate) {
    ctx.res.once('finish', () => {
      const status = ctx.res.statusCode;
      if (path === '/pi/token') {
        console.log(JSON.stringify({event:'oauth_token_exchange',status}));
        return;
      }
      const location = ctx.res.getHeader('location');
      if (typeof location !== 'string') return;
      try {
        const url = new URL(location);
        if (url.origin !== 'https://chatgpt.com') return;
        const callback = url.pathname === '/connector_platform_oauth_redirect' ? 'stable' : /^\/connector\/oauth\/[A-Za-z0-9_-]+$/.test(url.pathname) ? 'specific' : null;
        if (callback) console.log(JSON.stringify({event:'oauth_browser_handoff',status,callback,outcome:url.searchParams.has('code')?'code':url.searchParams.has('error')?'error':'other'}));
      } catch { /* internal relative redirects are not callback events */ }
    });
  }
  await next();
});

app.use(bodyParser({ enableTypes: ['json','form'], jsonLimit: '8kb', formLimit: '8kb' }));
const router = new Router({ prefix: '/pi' });
const metadataRouter = new Router();
function csrfToken() { return randomBytes(32).toString('base64url'); }
const OWNER_CSRF_COOKIE='__Host-hermes-owner-csrf';
function csrfMatches(ctx, value, cookieName='__Host-hermes-oauth-csrf') {
  const cookie = ctx.cookies.get(cookieName);
  if (typeof cookie !== 'string' || typeof value !== 'string') return false;
  const a = Buffer.from(cookie); const b = Buffer.from(value);
  return a.length === b.length && timingSafeEqual(a,b);
}
function interactionPage(ctx, { title, subtitle, body, status=200, ownerControls=false, clientId='' }) {
  const cookieName=ownerControls?OWNER_CSRF_COOKIE:'__Host-hermes-oauth-csrf';
  const existing=ownerControls?ctx.cookies.get(cookieName):null;
  // Owner controls have their own token, shared across review tabs. OAuth
  // interactions retain their independently rotated token.
  const csrf=typeof existing==='string'&&/^[A-Za-z0-9_-]{43}$/.test(existing)?existing:csrfToken();
  ctx.cookies.set(cookieName, csrf, { httpOnly: true, secure: true, sameSite: 'strict', path: '/', maxAge: ownerControls?OWNER_SESSION_MS:300000 });
  const page=renderInteraction({ title, subtitle, body, csrf, clientId });
  ctx.status=status;
  ctx.type='html';
  ctx.set('Cache-Control','no-store');
  // Native HTML POST forms can emit Origin: null under no-referrer.
  // Only send the HTTPS origin, never the task/query or credentials.
  ctx.set('Referrer-Policy',ownerControls?'strict-origin':'no-referrer');
  ctx.set('Content-Security-Policy',page.policy);
  ctx.set('X-Content-Type-Options','nosniff');
  ctx.body=page.html;
}
function loginPage(ctx, error='', status=200, clientId='') {
  return interactionPage(ctx,{title:'Sign in to Coneale',subtitle:'Your private identity.',body:loginBody(ctx.params.uid,error),status,clientId});
}
router.get('/auth/interaction/:uid', async (ctx) => {
  const details = await provider.interactionDetails(ctx.req, ctx.res);
  if (details.uid !== ctx.params.uid) { ctx.status = 400; ctx.body = 'Invalid interaction'; return; }
  const reqId = requestId(ctx);
  if (details.prompt.name === 'login') {
    return loginPage(ctx,'',200,details.params.client_id);
  }
  if (details.prompt.name === 'consent') {
    const policy=consentRequest(details.params,portfolioEnabled);
    const requested=policy?.requested;
    if (!requested) { ctx.status = 400; ctx.body = 'Unsupported scope requested'; return; }
    const client = await provider.Client.find(details.params.client_id);
    return interactionPage(ctx,{title:'Authorize access',subtitle:'Stay in control.',clientId:details.params.client_id,body:consentBody(ctx.params.uid,client?.clientName || details.params.client_id,requested,{clientId:details.params.client_id,implicitRefresh:trustedPersistentClient(client)&&!requested.includes('offline_access'),defaultDuration:DEFAULT_GRANT_SECONDS})});
  }
  ctx.status = 400; ctx.body = 'Unsupported authorization interaction';
});
router.post('/auth/interaction/:uid/login', async (ctx) => {
  const details = await provider.interactionDetails(ctx.req, ctx.res);
  if (details.uid !== ctx.params.uid || details.prompt.name !== 'login' || !csrfMatches(ctx, ctx.request.body?.csrf)) { ctx.status=403; ctx.body='Invalid request'; return; }
  try {
    const ownerId = await authenticateOwner(ctx.request.body?.method, ctx.request.body?.email, ctx.request.body?.credential, requestId(ctx));
    if (!ownerId) { await audit(db,'owner_login',null,null,'rejected',requestId(ctx)); return loginPage(ctx,'Invalid credentials or too many attempts. Try again with a fresh code.',401,details.params.client_id); }
    await recordOwnerLogin(ownerId, requestId(ctx));
    await provider.interactionFinished(ctx.req,ctx.res,{login:{accountId:ownerId}},{mergeWithLastSubmission:true});
  } catch (error) {
    console.error(JSON.stringify({event:'owner_login_unavailable',request_id:requestId(ctx),error:error?.name||'Error'}));
    return loginPage(ctx,'Owner authentication is temporarily unavailable. Please try again.',503,details.params.client_id);
  }
});
router.post('/auth/interaction/:uid/consent', async (ctx) => {
  const details = await provider.interactionDetails(ctx.req, ctx.res);
  if (details.uid !== ctx.params.uid || details.prompt.name !== 'consent' || !csrfMatches(ctx, ctx.request.body?.csrf)) { ctx.status=403; ctx.body='Invalid request'; return; }
  const ownerId = process.env.HERMES_OWNER_USER_ID;
  const policy=consentRequest(details.params,portfolioEnabled);
  const requested=policy?.requested;
  if (!requested || !ownerId || details.session?.accountId !== ownerId) { ctx.status=403; ctx.body='Owner approval required'; return; }
  try {
    const requestedDuration = duration(ctx.request.body?.duration || DEFAULT_GRANT_SECONDS);
    const clientId = details.params.client_id;
    const client=await provider.Client.find(clientId);
    const {allowed,denied}=selectedConsentScopes(requested,ctx.request.body);
    if (!allowed.some(scope=>policy.scopes.includes(scope))) {
      await audit(db,'client_consent',ownerId,clientId,'denied',requestId(ctx));
      await provider.interactionFinished(ctx.req,ctx.res,{error:'access_denied',error_description:'No application permissions selected'},{mergeWithLastSubmission:false});
      return;
    }
    const implicitAllowed=trustedPersistentClient(client)&&!requested.includes('offline_access')&&ctx.request.body?.implicit_refresh==='yes';
    if (ctx.request.body?.implicit_refresh !== undefined && !implicitAllowed) throw new Error('Invalid renewal selection');
    const old=details.grantId ? await provider.Grant.find(details.grantId) : undefined;
    if (old && (old.accountId !== ownerId || old.clientId !== clientId)) throw new Error('Grant owner or client mismatch');
    // Fresh grant: a previously accepted or rejected permission must not leak
    // into the new selection. Retire only the replaced session grant.
    const grant = new provider.Grant({ accountId: ownerId, clientId });
    const resourceScopes = allowed.filter(scope=>policy.scopes.includes(scope));
    const resourceDenied = denied.filter(scope=>policy.scopes.includes(scope));
    grant.addOIDCScope(allowed.join(' '));
    if (resourceScopes.length) grant.addResourceScope(policy.target,resourceScopes.join(' '));
    const oidcDenied=new Set(denied);
    if (!implicitAllowed && !allowed.includes('offline_access')) oidcDenied.add('offline_access');
    if (oidcDenied.size) grant.rejectOIDCScope([...oidcDenied].join(' '));
    if (resourceDenied.length) grant.rejectResourceScope(policy.target,resourceDenied.join(' '));
    const grantId = await grant.save();
    const saved = await provider.Grant.find(grantId);
    const effectiveOIDC=new Set((saved?.getOIDCScope()||'').split(' ').filter(Boolean));
    const effectiveResource=new Set((saved?.getResourceScope(policy.target)||'').split(' ').filter(Boolean));
    if (!saved || effectiveOIDC.size!==allowed.length || allowed.some(scope=>!effectiveOIDC.has(scope))
        || effectiveResource.size!==resourceScopes.length || resourceScopes.some(scope=>!effectiveResource.has(scope))) {
      throw new Error('Consent grant did not persist exactly the selected scopes');
    }
    if (!testMode && !await setGrantPolicy(db,ownerId,grantId,requestedDuration)) throw new Error('Grant policy could not be saved');
    if (old) {
      if (!testMode && !await setGrantPolicy(db,ownerId,old.jti,0,true)) throw new Error('Prior grant could not be retired');
      await old.destroy();
    }
    await audit(db,'client_consent',ownerId,clientId,'approved',requestId(ctx));
    await provider.interactionFinished(ctx.req,ctx.res,{consent:{grantId}},{mergeWithLastSubmission:true});
  } catch (error) {
    console.error(JSON.stringify({event:'consent_failed',request_id:requestId(ctx),error:error?.name||'Error'}));
    return interactionPage(ctx,{title:'Authorization interrupted',subtitle:'Try again.',body:'<div class="panel"><p>Coneale could not finish the consent request. Return to the requesting application and start a new sign-in to retry safely.</p></div>',status:503});
  }
});
router.post('/auth/interaction/:uid/deny', async (ctx) => {
  const details=await provider.interactionDetails(ctx.req,ctx.res);
  if (details.uid!==ctx.params.uid || details.prompt.name!=='consent' || !csrfMatches(ctx,ctx.request.body?.csrf)
      || details.session?.accountId!==process.env.HERMES_OWNER_USER_ID) {
    ctx.status=403;ctx.body='Invalid request';return;
  }
  await audit(db,'client_consent',details.session.accountId,details.params.client_id,'denied',requestId(ctx));
  await provider.interactionFinished(ctx.req,ctx.res,{error:'access_denied',error_description:'The owner declined access'},{mergeWithLastSubmission:false});
});
// The existing owner identity protects management. Never expose these actions
// through an external MCP token or an inference model. Telegram links here.
const ADMIN_COOKIE='__Host-hermes-grant-admin';
function adminActive(ctx) { return isOwnerSessionActive(ctx.cookies.get(ADMIN_COOKIE,{signed:true}),Date.now()); }
const APPROVAL_COOKIE='__Host-hermes-approval-session';
const APPROVAL_SESSION_MS=8*60*60*1000;
function approvalActive(ctx) {
  const expiry=Number(ctx.cookies.get(APPROVAL_COOKIE,{signed:true}));
  return adminActive(ctx)||(Number.isFinite(expiry)&&expiry>Date.now()&&expiry<=Date.now()+APPROVAL_SESSION_MS);
}
function sameOrigin(ctx) { return ctx.get('origin')===new URL(issuer).origin; }
function ownerPage(ctx, options) { return interactionPage(ctx,{...options,ownerControls:true}); }
function ownerCsrfMatches(ctx,value) { return csrfMatches(ctx,value,OWNER_CSRF_COOKIE); }
function approvalFailure(ctx,reason,selected,status=403) {
  // No credentials, payloads, tokens, cookies, or origin values in logs.
  console.warn(JSON.stringify({event:'owner_approval_rejected',reason,status,request_id:requestId(ctx),task:selected?.task||null}));
  const messages={
    origin:'Your browser did not send the required same-site origin. Open the review link in your regular browser.',
    csrf:'This review page expired or changed. Open a fresh review before deciding.',
    session:'Your owner session expired. Sign in again, then review the exact task.',
    invalid:'The approval selection was incomplete. Reopen the approval queue.',
    unresolved:'The task could not be confirmed as resolved. Reopen the queue and check its current state before deciding again.',
    unavailable:'The approval service is temporarily unavailable.'
  };
  const link=selected?approvalPath(selected.task,selected.intent):'/pi/auth/approvals';
  return ownerPage(ctx,{title:'Decision not confirmed',subtitle:'No approval success was confirmed.',status,body:'<p class="error" role="alert">'+escapeHtml(messages[reason]||messages.unresolved)+'</p><p><a href="'+escapeHtml(link)+'">Open a fresh review</a></p>'});
}
function adminPage(ctx, error='', status=200) {
  const body=loginBody('grant-manager',error).replace('/pi/auth/interaction/grant-manager/login','/pi/auth/sessions/login');
  return ownerPage(ctx,{title:'Sign in to Coneale',subtitle:'Verify your identity to manage connected apps and sessions.',body,status});
}
function durationOptions() {
  return DURATIONS.map((s,i)=>'<option value="'+s+'">'+['1 hour','1 day','7 days','30 days','90 days'][i]+'</option>').join('');
}
router.get('/auth/sessions', async ctx => {
  if (!adminActive(ctx)) return adminPage(ctx);
  const [rows,auditData]=await Promise.all([listGrants(db,process.env.HERMES_OWNER_USER_ID),paiApi('/v1/audit?limit=25')]);
  const cards=rows.map(row=>{
    const id=escapeHtml(row.id);
    const fields='<p>'+escapeHtml(row.client)+'</p><p>Created: '+escapeHtml(row.created)+'<br>Maximum expiry: '+escapeHtml(row.hard_expires)+'</p><p>Status: '+escapeHtml(row.status)+'<br>Expires: '+escapeHtml(row.expires)+'<br>Last access token issued: '+escapeHtml(row.last_issued||'Not recorded')+'</p><p>Scopes: '+escapeHtml(row.scopes||'')+'</p>';
    const controls=row.status==='active' ? '<form method="post" action="/pi/auth/sessions/change"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="grant" value="'+id+'"><label>Valid from now (capped at original grant expiry)</label><select name="duration">'+durationOptions()+'</select><div class="actions"><input type="hidden" name="operation" value="extend"><button class="primary" type="submit">Set validity</button></div></form><form method="post" action="/pi/auth/sessions/change" class="actions"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="grant" value="'+id+'"><input type="hidden" name="operation" value="revoke"><button class="secondary" type="submit">Revoke access</button></form>' : '';
    return '<section class="panel"><h2>Client authorization</h2>'+fields+controls+'</section>';
  }).join('');
  const auditRows=(auditData?.events||[]).map(e=>'<tr><td>'+escapeHtml(e.timestamp||'')+'</td><td>'+escapeHtml(e.client_id||'')+'</td><td>'+escapeHtml(e.target_node||'')+'</td><td>'+escapeHtml(e.operation||'')+'</td><td>'+statusPill(e.outcome||e.approval_status)+'</td></tr>').join('');
  const auditPanel='<section class="panel"><h2>Recent control-plane audit events</h2>'+(auditRows?'<div class="console-table-wrap"><table class="console-table"><thead><tr><th>Timestamp</th><th>Client</th><th>Target</th><th>Operation</th><th>Outcome</th></tr></thead><tbody>'+auditRows+'</tbody></table></div>':'<p class="empty-state">No audit records returned.</p>')+'</section>';
  ownerPage(ctx,{title:'Connected sessions',subtitle:'Security & access · Authorized OAuth clients, session grants, scopes, and recent audit events.',body:ownerNavigation+'<p>Each entry is an OAuth grant, not a conversation. Changes do not cancel tasks already running.</p>'+(cards||'<p>No grants found.</p>')+auditPanel+'<div class="panel"><form method="post" action="/pi/auth/sessions/logout"><input type="hidden" name="csrf" value="{{CSRF}}"><button>Sign out of session manager</button></form></div>'});
});
router.post('/auth/sessions/login', async ctx => {
  if (!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)) {ctx.status=403;return;}
  const owner=await authenticateOwner(ctx.request.body?.method,ctx.request.body?.email,ctx.request.body?.credential,requestId(ctx));
  if (!owner) return adminPage(ctx,'Invalid credentials or too many attempts.',401);
  await recordOwnerLogin(owner,requestId(ctx));
  ctx.cookies.set(ADMIN_COOKIE,String(ownerSessionExpiry()),{signed:true,secure:true,httpOnly:true,sameSite:'strict',path:'/',maxAge:OWNER_SESSION_MS});
  ctx.redirect('/pi/auth/sessions');ctx.status=303;
});
router.post('/auth/sessions/change', async ctx => {
  if (!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)) {ctx.status=403;return;}
  const {grant,operation,duration:seconds}=ctx.request.body||{};
  if (!['extend','revoke'].includes(operation)) {ctx.status=400;return;}
  try {
    const ok=await setGrantPolicy(db,process.env.HERMES_OWNER_USER_ID,grant,seconds,operation==='revoke');
    if (!ok) {ctx.status=409;ctx.body='Grant no longer active or unavailable.';return;}
  } catch {ctx.status=400;ctx.body='Unable to update this grant.';return;}
  await audit(db,'owner_grant_'+operation,process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
  await invalidateApiIntrospectionCache();
  ctx.redirect('/pi/auth/sessions');ctx.status=303;
});
router.post('/auth/sessions/logout',ctx=>{
  if (!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)) {ctx.status=403;return;}
  ctx.cookies.set(ADMIN_COOKIE,null,{signed:true,secure:true,httpOnly:true,sameSite:'strict',path:'/'});
  ctx.redirect('/pi/auth/sessions');ctx.status=303;
});

const ADMIN_ORIGIN='https://ai.bchbenjamin.in';
const LEGACY_ADMIN_ORIGIN='https://coneale.bchbenjamin.in';
const CENTRAL_OAUTH_CALLBACK=`${ADMIN_ORIGIN}/pi/auth/connections/oauth/callback`;
const pendingMcpOAuthFlows=new Map();
const pendingMcpOAuthTokens=new Map();
function prunePendingOAuth(){const now=Date.now();for(const [k,v] of pendingMcpOAuthFlows)if(v.expiresAt<=now)pendingMcpOAuthFlows.delete(k);for(const [k,v] of pendingMcpOAuthTokens)if(v.expiresAt<=now)pendingMcpOAuthTokens.delete(k);}
function adminSameOrigin(ctx){return sameOrigin(ctx)||ctx.get('origin')===ADMIN_ORIGIN||ctx.get('origin')===LEGACY_ADMIN_ORIGIN;}
let mcpRegistry=null,registryBroker=null;
if(!testMode){
  try{
    const key=Buffer.from((await readFile('/etc/hermes-auth/mcp-registry-key','utf8')).trim(),'hex');
    const token=(await readFile('/etc/hermes-auth/mcp-registry-broker-token','utf8')).trim();
    if(key.length!==32||! /^[a-f0-9]{64}$/.test(token))throw Error('Registry configuration invalid');
    mcpRegistry=new Registry('/var/lib/hermes-auth/coneale-mcp-registry.enc',key);
    await mcpRegistry.migrateLegacy();
    registryBroker=broker(mcpRegistry,token);
    registryBroker.requestTimeout=15000;
    await new Promise((resolve,reject)=>registryBroker.once('error',reject).listen(18086,'127.0.0.1',resolve));
  }catch{
    mcpRegistry=null;registryBroker=null;
    console.warn(JSON.stringify({event:'mcp_registry_unavailable'}));
  }
}
const connectionsPath='/pi/auth/connections';
const overviewPath='/pi/auth/overview';
const ownerNavigation='<nav aria-label="Administration">'
  +'<a href="/pi/auth/overview">Overview</a>'
  +'<a href="/pi/auth/nodes">Nodes</a>'
  +'<a href="/pi/auth/tasks">Tasks</a>'
  +'<a href="/pi/auth/cloud">Cloud</a>'
  +'<a href="/pi/auth/connections">Integrations</a>'
  +'<a href="/pi/auth/skills">Skills</a>'
  +'<a href="/pi/auth/workflows">Workflows</a>'
  +'<a href="/pi/auth/sessions">Security &amp; access</a>'
  +'<a href="/pi/auth/browser">Browser sessions</a>'
  +'<a href="/pi/auth/approvals">Approvals</a>'
  +'<a href="/pi/auth/settings">Settings</a>'
  +'</nav>';

async function paiApi(path,method='GET',body=null){
  const apiToken = consoleApiToken || approvalBridge?.token;
  if(!apiToken)return null;
  try{
    const opts={method,headers:{Authorization:'Bearer '+apiToken,Accept:'application/json'},redirect:'error',signal:AbortSignal.timeout(8000)};
    if(body!==null){opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(body);}
    const res=await fetch((approvalBridge?.apiBase||(testMode&&process.env.PAI_TEST_APPROVAL_API_BASE)||'http://127.0.0.1:8000')+path,opts);
    if(!res.ok)return null;
    return await res.json();
  }catch{return null;}
}

async function mcpApi(path){
  const apiToken = consoleApiToken || approvalBridge?.token;
  if(!apiToken)return null;
  try{
    const base=(testMode&&process.env.PAI_TEST_MCP_BASE)||'http://127.0.0.1:8765';
    const res=await fetch(base+path,{headers:{Authorization:'Bearer '+apiToken,Accept:'application/json'},redirect:'error',signal:AbortSignal.timeout(8000)});
    if(!res.ok)return null;
    return await res.json();
  }catch{return null;}
}

function statusPill(state){
  const s=String(state||'unknown').toLowerCase();
  const cls=['online','connected','connected_operational','succeeded','completed','active','healthy','operational','eligible'].includes(s)?'is-ok'
    :(['running','queued','cancelling','waiting_for_worker','insufficient_permissions','authorization_required','connected_degraded','degraded','upstream_sync_delayed','runtime_incompatible'].includes(s)?'is-warn'
    :(['failed','timed_out','interrupted','expired','revoked','offline','error','unreachable','rate_limited'].includes(s)?'is-err':'is-muted'));
  return '<span class="pill '+cls+'">'+escapeHtml(String(state||'unknown'))+'</span>';
}

async function controllerResources(){
  const [memory,disk]=await Promise.all([readFile('/proc/meminfo','utf8'),statfs('/var/lib/hermes-auth')]);
  const value=name=>Number(new RegExp('^'+name+': +([0-9]+)','m').exec(memory)?.[1]);
  const mib=kib=>Number.isFinite(kib)?Math.round(kib/1024)+' MiB':'Unavailable';
  return [
    ['CPU',availableParallelism()+' logical CPUs · '+loadavg()[0].toFixed(2)+' one-minute load'],
    ['RAM',mib(value('MemAvailable'))+' available / '+mib(value('MemTotal'))],
    ['Swap',mib(value('SwapTotal')-value('SwapFree'))+' used / '+mib(value('SwapTotal'))],
    ['OAuth storage',Math.round(disk.bavail*disk.bsize/1024**2)+' MiB free']
  ];
}

async function loopbackProbe(url,status){
  try{
    const response=await fetch(url,{redirect:'error',signal:AbortSignal.timeout(2000)});
    const matched=response.status===status;
    await response.body?.cancel();
    return matched;
  }catch{return false;}
}

async function sharedSkills(){
  let rows;
  try {
    const manifest=JSON.parse(await readFile('/opt/personal-ai/pai_mcp/capability_catalog.json','utf8'));
    rows=manifest.capabilities.filter(entry=>entry.kind==='skill');
  }catch{
    return '<section class="panel" id="skills"><h2>Shared skills</h2><p role="alert">The deployed shared catalog could not be loaded.</p></section>';
  }
  const nodesData=await paiApi('/v1/nodes');
  const onlineWorkers=(nodesData?.nodes||[]).filter(n=>n.status==='online'&&n.tier!=='control_plane');
  const cards=rows.map(skill=>{
    const reqCaps=(skill.required_capabilities||[]).map(c=>String(c).toLowerCase());
    const eligible=onlineWorkers.filter(n=>{
      const caps=new Set((n.capabilities||[]).map(c=>String(c).toLowerCase()));
      return reqCaps.every(r=>caps.has(r));
    }).map(n=>n.node_id);
    const deps=(skill.runtime_dependencies||skill.dependencies||[]).join(', ')||'None';
    const plats=(skill.supported_platforms||['any']).join(', ');
    const badge=reqCaps.length?(eligible.length?statusPill('eligible'):statusPill('worker_offline')):statusPill('central');
    return '<article class="console-card"><h2>'+escapeHtml(skill.id)+' '+badge+'</h2>'
      +'<p>'+escapeHtml(skill.access||'Central Oracle skill catalog')+'</p>'
      +'<dl><dt>Version / Scope</dt><dd>'+escapeHtml((skill.version||'1.0.0')+' · '+(skill.scope||'context:read'))+'</dd>'
      +'<dt>Required capabilities</dt><dd>'+escapeHtml(reqCaps.join(', ')||'None (portable)')+'</dd>'
      +'<dt>Dependencies / Platforms</dt><dd>'+escapeHtml(deps+' · '+plats)+'</dd>'
      +'<dt>Preferred / Eligible online</dt><dd>'+escapeHtml((skill.preferred_worker||'auto')+' · '+(eligible.length?eligible.join(', '):'none online'))+'</dd></dl></article>';
  }).join('');
  return '<section class="panel" id="skills"><h2>Central skill &amp; capability catalogue ('+rows.length+' skills)</h2><p>Authoritative catalog lives on Oracle and stays discoverable even when Pi or other execution workers are offline.</p>'
    +'<div class="console-grid">'+cards+'</div></section>';
}
async function skillsPage(ctx){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  ownerPage(ctx,{title:'Skills & capabilities',subtitle:'Portable skill catalog, worker eligibility, and runtime dependencies.',body:ownerNavigation+await sharedSkills()});
}

async function overviewSections(){
  const responses=await Promise.allSettled([
    controllerResources(),approvalBridge?.api('/owner-overview'),
    listGrants(db,process.env.HERMES_OWNER_USER_ID),mcpRegistry?.adminList(),
    loopbackProbe('http://127.0.0.1:8000/health',200),
    loopbackProbe('http://127.0.0.1:8765/mcp',401),
    mcpApi('/beeper/health'),
    paiApi('/v1/cloud/summary'),
    paiApi('/v1/tasks?limit=10'),
    paiApi('/v1/diagnostics'),
    paiApi('/v1/deployments?limit=5')
  ]);
  const result=i=>responses[i].status==='fulfilled'?responses[i].value:null;
  const pair=(label,value)=>'<dt>'+escapeHtml(label)+'</dt><dd>'+escapeHtml(String(value))+'</dd>';
  const panel=(title,content)=>'<section class="panel"><h2>'+title+'</h2>'+content+'</section>';
  const facts=pairs=>'<dl>'+pairs.map(([label,value])=>pair(label,value)).join('')+'</dl>';
  const live=result(1),beeper=result(6),cloud=result(7),tasksData=result(8),diag=result(9),deps=result(10);
  const workersOnline=(live?.workers||[]).filter(w=>w.status==='online').length;
  const activeTasks=(tasksData?.tasks||[]).filter(t=>['running','queued','cancelling','waiting_for_worker'].includes(t.status)).length;
  const beeperLabel=beeper?(beeper.state+(beeper.latency_ms!=null?' ('+beeper.latency_ms+' ms)':'')):'Probe unavailable';
  const metrics='<div class="metric-grid">'
    +'<article class="metric-card"><p class="metric-label">Control plane</p><p class="metric-value">'+(result(4)&&result(5)?'Healthy':'Degraded')+'</p><p class="metric-sub">API &amp; MCP loopback probes</p></article>'
    +'<article class="metric-card"><p class="metric-label">Connected workers</p><p class="metric-value">'+(live?workersOnline+' / '+live.workers.length:'Unknown')+'</p><p class="metric-sub">Active execution nodes</p></article>'
    +'<article class="metric-card"><p class="metric-label">Active tasks</p><p class="metric-value">'+(tasksData?activeTasks:'Unknown')+'</p><p class="metric-sub">Pending approvals: '+(live?.pending??'Unknown')+'</p></article>'
    +'<article class="metric-card"><p class="metric-label">Cloud &amp; Beeper</p><p class="metric-value">'+(cloud?cloud.resources_total:'Unknown')+'</p><p class="metric-sub">Providers: '+(cloud?cloud.providers_connected+'/'+cloud.providers_total:'Unknown')+' · Beeper: '+escapeHtml(beeper?.state||'unknown')+'</p></article>'
    +'</div>';
  const rows=live?.workers?.map(w=>'<li>'+escapeHtml(w.node_id)+' · '+escapeHtml(w.status)+' '+statusPill(w.status)
    +' · Last heartbeat '+escapeHtml(w.last_seen||'unavailable')+'</li>').join('');
  const warnings=(diag?.findings||[]).slice(0,8).map(f=>'<li>'+statusPill(f.category)+' '+escapeHtml(f.component+': '+f.detail)+'</li>').join('');
  const deploys=(deps?.deployments||[]).map(d=>'<li><span class="mono">'+escapeHtml(String(d.release||d.revision||d.task_id))+'</span> · '+statusPill(d.status)+' · '+escapeHtml(d.completed_at||d.created_at||'')+'</li>').join('');
  return metrics+'<div id="overview">'
    +panel('Controller &amp; Beeper health',facts([['OAuth &amp; console revision','owner-controls-v9'],
      ['Control-plane API',result(4)?'Health endpoint responding':'Health probe unavailable'],
      ['MCP endpoint',result(5)?'Authentication challenge responding':'Authentication probe unavailable'],
      ['Telegram relay',sameBotRelay?.isReady()?'Approval polling responding':'Approval polling unavailable'],
      ['Beeper integration',beeperLabel],
      ...(result(0)||[['Resource readings','Unavailable']])]))
    +panel('Access &amp; deployments',facts([
      ['Active OAuth grants',result(2)?.filter(row=>row.status==='active').length??'Unavailable'],
      ['Saved MCP connections',result(3)?.length??'Unavailable'],
      ['Pending Telegram approvals',live?.pending??'Unavailable'],
      ['Open diagnostics',diag?String(diag.finding_count):'Unavailable']
    ])+(deploys?'<h3>Recent deployments</h3><ul>'+deploys+'</ul>':''))
    +panel('Workers',rows?'<ul>'+rows+'</ul>':'<p>'+(live?'No workers registered.':'Worker status unavailable.')+'</p>')
    +panel('Incidents &amp; resource warnings',warnings?'<ul>'+warnings+'</ul>':'<p>No active resource warnings or recent failures recorded.</p>')+'</div>';
}
async function overviewPage(ctx){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  ownerPage(ctx,{title:'Coneale overview',subtitle:'Control plane health, connected workers, Beeper functional telemetry, cloud inventory, and warnings.',body:ownerNavigation+await overviewSections()});
}
async function nodesPage(ctx){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const previewTarget=String(ctx.query?.target_node||'auto').slice(0,80);
  const previewCaps=String(ctx.query?.required_capabilities||'').slice(0,200);
  const previewTools=String(ctx.query?.required_tools||'').slice(0,200);
  const reqBrowser=ctx.query?.require_browser==='1'||ctx.query?.require_browser==='true';
  const reqDesktop=ctx.query?.require_desktop==='1'||ctx.query?.require_desktop==='true';
  const previewQuery=new URLSearchParams({
    target_node:previewTarget,
    ...(previewCaps?{required_capabilities:previewCaps}:{}),
    ...(previewTools?{required_tools:previewTools}:{}),
    ...(reqBrowser?{require_browser:'true'}:{}),
    ...(reqDesktop?{require_desktop:'true'}:{}),
  });
  const [data,preview,sshInventory,sshCandidates]=await Promise.all([paiApi('/v1/nodes'),paiApi('/v1/nodes/placement-preview?'+previewQuery.toString()),paiApi('/v1/ssh-nodes'),paiApi('/v1/ssh-nodes/candidates')]);
  const nodes=data?.nodes||[];
  const cards=nodes.map(n=>{
    const m=n.metadata||{};
    const memAvail=m.memory_available_kb?Math.round(m.memory_available_kb/1024)+' MiB':'Unknown';
    const memTot=m.memory_total_kb?Math.round(m.memory_total_kb/1024)+' MiB':(n.ram_mb?n.ram_mb+' MiB':'Unknown');
    const storage=m.storage_total_mb?m.storage_available_mb+' MiB free / '+m.storage_total_mb+' MiB'+(m.low_disk_warning?' (LOW DISK)':''):'Unknown';
    const desktopLabel=(m.desktop_session||'headless')+(m.desktop_via?' ('+m.desktop_via+')':'');
    const caps=(n.capabilities||[]).join(', ')||'None';
    const tools=m.installed_tools?Object.entries(m.installed_tools).filter(([,v])=>v).map(([k])=>k).join(', ')||'None':'Not reported';
    const workloads=[];
    if(n.status==='online'){
      workloads.push('portable-exec');
      if(m.browser_available)workloads.push('browser');
      if(m.desktop_available)workloads.push('graphical');
      if((n.capabilities||[]).includes('study'))workloads.push('study');
    }
    return '<article class="console-card"><h2>'+escapeHtml(n.node_id)+' '+statusPill(n.status)+'</h2>'
      +'<dl><dt>Host / Architecture</dt><dd>'+escapeHtml((n.hostname||'unknown')+' · '+(n.architecture||'unknown'))+'</dd>'
      +'<dt>Tier / Tailscale</dt><dd>'+escapeHtml((n.tier||'worker')+' · '+(n.tailscale_ip||'Unknown'))+'</dd>'
      +'<dt>Last heartbeat</dt><dd>'+escapeHtml(n.last_seen||'Never')+'</dd>'
      +'<dt>Memory / Storage</dt><dd>'+escapeHtml(memAvail+' free / '+memTot+' · '+storage)+'</dd>'
      +'<dt>Enrollment access</dt><dd>'+escapeHtml(n.access_state||'unknown')+'</dd>'
      +'<dt>Desktop / Browser</dt><dd>'+escapeHtml(desktopLabel+' · '+(m.browser_binary||'none'))+'</dd>'
      +'<dt>Workload eligibility</dt><dd>'+escapeHtml(workloads.join(', ')||'offline/blocked')+'</dd>'
      +'<dt>Capabilities / Tools</dt><dd>'+escapeHtml(caps+' | '+tools)+'</dd></dl>'
      +((n.tier==='control_plane'||n.tier==='primary_worker'||n.execution_role==='control_plane'||['oracle','control-plane','pi5'].includes(n.node_id))?'':'<form method="post" action="/pi/auth/nodes" class="node-revoke-form"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="node_id" value="'+escapeHtml(n.node_id)+'"><label class="permission-check"><input type="checkbox" name="confirm" value="yes" required><span>Confirm access revocation. Registry history is retained; the machine is not shut down or erased.</span></label><div class="actions"><button class="secondary" name="action" value="revoke">Revoke access</button><label>For permanent registry removal, type the node ID<input name="confirm_node_id" autocomplete="off" placeholder="Exact node ID"></label><button class="secondary" name="action" value="remove">Permanently remove node</button></div></form>')
      +'</article>';
  }).join('');
  const previewBox='<section class="panel"><h2>Execution placement preview</h2>'
    +'<form method="get" action="/pi/auth/nodes" class="inline-grid">'
    +'<div><label for="pv-target">Target mode / node</label><input id="pv-target" name="target_node" value="'+escapeHtml(previewTarget)+'" placeholder="auto or pi5"></div>'
    +'<div><label for="pv-caps">Required capabilities</label><input id="pv-caps" name="required_capabilities" value="'+escapeHtml(previewCaps)+'" placeholder="terminal,graphical,study"></div>'
    +'<div><label for="pv-tools">Required tools</label><input id="pv-tools" name="required_tools" value="'+escapeHtml(previewTools)+'" placeholder="gh,wrangler,render"></div>'
    +'<div><button class="primary" type="submit">Preview placement</button></div></form>'
    +(preview?'<p>Decision: '+statusPill(preview.reason_code)+' Selected: <span class="mono">'+escapeHtml(preview.selected_node||'none')+'</span> — '+escapeHtml(preview.explanation||'')+'</p>'
      +(preview.rejected_workers?.length?'<ul>'+preview.rejected_workers.map(r=>'<li><span class="mono">'+escapeHtml(r.node_id)+'</span> ('+escapeHtml(r.status)+'): '+escapeHtml((r.reasons||[]).join('; '))+'</li>').join('')+'</ul>':'')
      :'<p class="hint">Placement preview unavailable.</p>')+'</section>';
  const notice=String(ctx.query?.notice||'').slice(0,300);
  ownerPage(ctx,{title:'Execution nodes',subtitle:'Authoritative worker inventory, hardware utilization, workload eligibility, and placement preview.',body:ownerNavigation+sshNodePanel(sshInventory,sshCandidates)+(notice?'<p class="admin-feedback" role="status">'+escapeHtml(notice)+'</p>':'')+nodes.map(managedNodePanel).join('')+previewBox+(nodes.length?'<div class="console-grid">'+cards+'</div>':'<p class="empty-state">No execution workers registered or API unavailable.</p>')});
}
async function cloudPage(ctx,notice=''){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const [summary,cliData,resData,nodeData]=await Promise.all([paiApi('/v1/cloud/summary'),paiApi('/v1/cloud/cli-status?run_auth_check=false'),paiApi('/v1/cloud/resources?limit=100'),paiApi('/v1/nodes')]);
  const providers=(summary?.providers||[]).filter(p=>['oci','gcp'].includes(p.provider));
  const clis=(cliData?.clis||[]).filter(c=>['oci','gcp'].includes(c.provider));
  const resources=(resData?.resources||[]).filter(r=>['oci','gcp'].includes(r.provider));
  const nodes=nodeData?.nodes||[];
  const nodeTelemetry=await Promise.all(nodes.map(async node=>{
    const metrics=await paiApi('/v1/nodes/'+encodeURIComponent(node.node_id)+'/metrics?window=1h');
    return {node,metrics:metrics?.metrics||[]};
  }));
  const nodeCards=nodeTelemetry.map(({node,metrics})=>{
    const latest=metrics[metrics.length-1]||{};
    const spark=(key)=>{
      const values=metrics.map(sample=>sample[key]).filter(value=>typeof value==='number'&&Number.isFinite(value));
      if(values.length<2)return '<p class="telemetry-empty">Collecting samples…</p>';
      const low=Math.min(...values), span=Math.max(1,Math.max(...values)-low);
      const points=values.map((value,index)=>(index/(values.length-1)*260).toFixed(1)+','+(44-(value-low)/span*36).toFixed(1)).join(' ');
      return '<svg class="health-spark" viewBox="0 0 260 52" role="img" aria-label="'+escapeHtml(key.replaceAll('_',' '))+' last hour"><polyline points="'+points+'"/></svg>';
    };
    const percent=value=>typeof value==='number'?value.toFixed(1)+'%':'—';
    const seen=node.last_seen?new Date(node.last_seen).toLocaleString():'Never';
    return '<article class="console-card node-health-card" data-node-health data-node-id="'+escapeHtml(node.node_id)+'" data-metrics-url="/pi/auth/cloud/node-metrics?node='+encodeURIComponent(node.node_id)+'&amp;window=1h">'
      +'<div class="node-health-head"><h2>'+escapeHtml(node.hostname||node.node_id)+'</h2>'+statusPill(node.status||'unknown')+'</div>'
      +'<p class="hint mono">'+escapeHtml(node.node_id)+' · '+escapeHtml(node.architecture||'architecture unknown')+'</p>'
      +'<p class="hint">Last heartbeat: <span data-node-seen>'+escapeHtml(seen)+'</span></p>'
      +(metrics.length
        ?'<div class="node-health-metrics"><div><span>CPU</span><strong data-metric="cpu_percent">'+percent(latest.cpu_percent)+'</strong>'+spark('cpu_percent')+'</div>'
          +'<div><span>RAM</span><strong data-metric="memory_used_percent">'+percent(latest.memory_used_percent)+'</strong>'+spark('memory_used_percent')+'</div>'
          +'<div><span>Disk</span><strong data-metric="storage_used_percent">'+percent(latest.storage_used_percent)+'</strong>'+spark('storage_used_percent')+'</div></div>'
          +'<p class="hint">Load average: <span data-metric="load1">'+(latest.load1!=null?escapeHtml(String(latest.load1)):'—')+'</span> / <span data-metric="load5">'+(latest.load5!=null?escapeHtml(String(latest.load5)):'—')+'</span></p>'
        :'<p class="empty-state">Telemetry not reporting yet. This node needs to send CPU, memory and storage heartbeat samples before graphs can be drawn.</p>')
      +'<label class="node-window-label">History <select data-node-window><option value="1h">1 hour</option><option value="6h">6 hours</option><option value="24h">24 hours</option><option value="7d">7 days</option></select></label>'
      +'</article>';
  }).join('');
  const nodeSection='<section id="infrastructure-health"><div class="node-health-heading"><div><h2>Live infrastructure health</h2><p class="hint">Measured heartbeat telemetry from registered nodes. New nodes appear automatically; missing telemetry is never filled with estimates.</p></div><span class="hint" data-last-refresh>Auto-refresh every 15 seconds</span></div>'
    +(nodeCards?'<div class="console-grid">'+nodeCards+'</div>':'<p class="empty-state">No registered nodes are reporting yet.</p>')+'</section>';
  const gcpProvider=providers.find(provider=>provider.provider==='gcp');
  const additionalSources=[
    {name:'Oracle control-plane VM',state:'not_reporting',detail:'The control-plane host is not yet publishing host-level metrics to the node history store.'},
    {name:'AWARESPAN training VM',state:'ssh_verified',detail:'Pi-to-Oracle SSH and remote root execution are verified. A telemetry-only heartbeat agent has not been installed on this VM.'},
    {name:'Google Cloud compute',state:gcpProvider?.auth_state||'not_connected',detail:'Connect GCP and grant Cloud Monitoring read access before VM CPU/RAM/disk history can be collected.'},
  ];
  const coverageSection='<section id="monitoring-coverage"><div class="node-health-heading"><div><h2>Additional monitoring sources</h2><p class="hint">These machines are in the initial monitoring scope but do not yet have a reporting source. They will get graphs when telemetry is connected.</p></div></div><div class="console-grid">'
    +additionalSources.map(source=>'<article class="console-card"><div class="node-health-head"><h3>'+escapeHtml(source.name)+'</h3>'+statusPill(source.state)+'</div><p class="hint">'+escapeHtml(source.detail)+'</p></article>').join('')
    +'</div></section>';
  const providerCards=providers.map(p=>'<article class="console-card"><h2>'+escapeHtml(p.display_name||p.provider)+' '+statusPill(p.auth_state)+'</h2>'
    +'<p>Account: '+escapeHtml(p.account_name||p.account_id||'Not configured')+'</p>'
    +'<p>Last sync: '+escapeHtml(p.last_synced_at||'Not synced yet')+'</p>'
    +'<p>Capabilities: '+escapeHtml((p.capabilities||[]).join(', ')||'None synced')+'</p>'
    +'<p>Estimated / actual cost: '+escapeHtml(String(p.expenditure?.estimated||'unknown')+' / '+String(p.expenditure?.actual||'unknown'))+'</p>'
    +(p.missing_permissions?.length?'<p class="hint">Missing permissions: '+escapeHtml(p.missing_permissions.join(', '))+'</p>':'')
    +(p.error?'<p class="hint">'+escapeHtml(p.error)+'</p>':'')
    +'<form method="post" action="/pi/auth/cloud"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="provider" value="'+escapeHtml(p.provider)+'">'
    +'<label>Account name <input name="account_name" maxlength="128" value="'+escapeHtml(p.account_name||'')+'" placeholder="Optional display name"></label>'
    +'<label>Account / project ID <input name="account_id" maxlength="128" value="'+escapeHtml(p.account_id||'')+'" placeholder="Optional account or project ID"></label>'
    +'<label>Credential file path <input name="credential_path" maxlength="256" value="'+escapeHtml(p.config?.credential_path||'')+'" placeholder="/etc/personal-ai/cloud/'+escapeHtml(p.provider)+'-credential"></label>'
    +'<p class="hint">Store the secret in the protected Oracle credential directory first. This form sends only the file path, not the secret.</p>'
    +'<div class="actions"><button class="primary" name="action" value="connect">Authenticate / configure</button><button class="secondary" name="action" value="sync">Test &amp; sync</button><button class="secondary" name="action" value="revoke">Revoke</button></div></form></article>').join('');
  const cliRows=clis.map(c=>'<tr><td>'+escapeHtml(c.cli)+'</td><td>'+escapeHtml(c.provider)+'</td><td>'+escapeHtml((c.node_id||'control-plane')+' · '+(c.availability_scope||c.installation_scope||'system'))+'</td><td>'+statusPill(c.status)+'</td><td class="mono">'+escapeHtml(c.version||'—')+'</td><td class="mono">'+escapeHtml(c.path||'—')+'</td><td>'+escapeHtml(c.detail||'')+'</td></tr>').join('');
  const resRows=resources.slice(0,40).map(r=>'<tr><td>'+escapeHtml(r.provider)+'</td><td>'+escapeHtml(r.resource_type)+'</td><td>'+escapeHtml(r.name)+'</td><td>'+escapeHtml(r.region||'unknown')+'</td><td>'+statusPill(r.health)+'</td></tr>').join('');
  const guidance='<section class="panel"><h2>Central Oracle cloud credentials</h2><p>Place scoped provider credentials on Oracle under <span class="mono">/etc/personal-ai/cloud/</span> (<span class="mono">0640 root:pai-api</span>, e.g. <span class="mono">cloudflare-api.token</span>, <span class="mono">render-api.key</span>, <span class="mono">github-token</span>, <span class="mono">neon-api.key</span>, <span class="mono">turso-token</span>) so central sync works even while workers are offline.</p></section>';
  const body=ownerNavigation+(notice?'<p class="admin-feedback" role="status">'+escapeHtml(notice)+'</p>':'')
    +nodeSection
    +coverageSection
    +guidance
    +(providers.length?'<section><h2>Cloud providers</h2><div class="console-grid">'+providerCards+'</div></section>':'<p class="empty-state">Cloud inventory unavailable.</p>')
    +(clis.length?'<section><h2>Native CLI capabilities</h2><div class="console-table-wrap"><table class="console-table"><thead><tr><th>CLI</th><th>Provider</th><th>Node / Scope</th><th>Status</th><th>Version</th><th>Path</th><th>Detail</th></tr></thead><tbody>'+cliRows+'</tbody></table></div></section>':'')
    +(resources.length?'<section><h2>Central resource inventory ('+resources.length+')</h2><div class="console-table-wrap"><table class="console-table"><thead><tr><th>Provider</th><th>Type</th><th>Name</th><th>Region</th><th>Health</th></tr></thead><tbody>'+resRows+'</tbody></table></div></section>':'<p class="empty-state">No cloud resources synced yet. Run Sync inventory on a connected provider.</p>');
  ownerPage(ctx,{title:'Cloud & infrastructure',subtitle:'OCI and Google Cloud inventory plus live health telemetry for enrolled infrastructure nodes.',body});
}
async function tasksPage(ctx,notice=''){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const selectedId=String(ctx.query?.task_id||'').replace(/[^a-zA-Z0-9_-]/g,'');
  const [data,detail,logsData]=await Promise.all([
    paiApi('/v1/tasks?limit=50'),
    selectedId?paiApi('/v1/tasks/'+encodeURIComponent(selectedId)):Promise.resolve(null),
    selectedId?paiApi('/v1/tasks/'+encodeURIComponent(selectedId)+'/logs?after_seq=0&limit=100'):Promise.resolve(null),
  ]);
  const tasks=data?.tasks||[];
  const rows=tasks.map(t=>{
    const cancellable=['approval_required','queued','waiting_for_worker','running'].includes(t.status)&&t.operation!=='owner_maintenance';
    const cancelBtn=cancellable?'<form method="post" action="/pi/auth/tasks"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="task_id" value="'+escapeHtml(t.task_id)+'"><button class="secondary" name="action" value="cancel">Cancel</button></form>':'';
    return '<tr><td><a class="mono" href="/pi/auth/tasks?task_id='+encodeURIComponent(t.task_id)+'">'+escapeHtml(t.task_id)+'</a></td><td>'+escapeHtml(t.target_node)+'</td><td>'+escapeHtml(t.operation)+'</td><td>'+statusPill(t.lifecycle_state||t.status)+'</td><td>'+escapeHtml(String(t.timeout_seconds||300))+'s</td><td>'+escapeHtml(t.updated_at||t.created_at||'')+'</td><td>'+cancelBtn+'</td></tr>';
  }).join('');
  let detailPanel='';
  if(detail){
    const logText=(logsData?.logs||[]).map(l=>'['+l.seq+' '+l.stream+'] '+l.chunk).join('\n')||'No streamed logs recorded.';
    detailPanel='<section class="panel"><h2>Task detail: <span class="mono">'+escapeHtml(detail.task_id)+'</span> '+statusPill(detail.lifecycle_state||detail.status)+'</h2>'
      +'<dl><dt>Node / Operation</dt><dd>'+escapeHtml(detail.target_node+' · '+detail.operation)+'</dd>'
      +'<dt>Timeout / Attempts</dt><dd>'+escapeHtml(String(detail.timeout_seconds||300)+'s · attempt '+String(detail.attempts||0)+'/'+String(detail.max_attempts||1))+'</dd>'
      +'<dt>Failure / Error</dt><dd>'+escapeHtml(detail.error||'None')+'</dd></dl>'
      +'<pre class="approval-payload">'+escapeHtml(logText)+'</pre>'
      +'<p><a href="/pi/auth/tasks">Clear selection</a></p></section>';
  }
  const body=ownerNavigation+(notice?'<p class="admin-feedback" role="status">'+escapeHtml(notice)+'</p>':'')
    +detailPanel
    +(tasks.length?'<div class="console-table-wrap"><table class="console-table"><thead><tr><th>Task ID (click for logs)</th><th>Node</th><th>Operation</th><th>State</th><th>Deadline</th><th>Updated</th><th>Action</th></tr></thead><tbody>'+rows+'</tbody></table></div>':'<p class="empty-state">No tasks recorded or task API unavailable.</p>');
  ownerPage(ctx,{title:'Tasks & execution',subtitle:'Asynchronous task queue, execution logs, failure inspection, and lifecycle control.',body});
}
async function workflowsPage(ctx,notice=''){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const [schedData,nodesData]=await Promise.all([paiApi('/v1/workflows/schedules'),paiApi('/v1/nodes')]);
  const schedules=schedData?.schedules||[];
  const workers=(nodesData?.nodes||[]).filter(n=>n.tier!=='control_plane').map(n=>n.node_id);
  const workerOpts=(workers.length?workers:['pi5']).map(w=>'<option value="'+escapeHtml(w)+'">'+escapeHtml(w)+'</option>').join('');
  const rows=schedules.map(s=>'<tr><td class="mono">'+escapeHtml(s.schedule_id)+'</td><td>'+escapeHtml(s.target_node)+'</td><td>'+escapeHtml(s.operation)+'</td><td>'+escapeHtml(String(s.interval_seconds))+'s</td><td>'+escapeHtml(s.next_run_at||'')+'</td><td>'+escapeHtml((s.last_run_at||'Never')+(s.last_task_id?' ('+s.last_task_id+')':''))+'</td><td>'+statusPill(s.enabled?(s.last_status||'enabled'):'cancelled')+'</td><td>'+(s.enabled?'<form method="post" action="/pi/auth/workflows"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="schedule_id" value="'+escapeHtml(s.schedule_id)+'"><button class="secondary" name="action" value="cancel">Cancel</button></form>':'')+'</td></tr>').join('');
  const createForm='<section class="panel"><h2>Create persistent workflow schedule</h2><form method="post" action="/pi/auth/workflows" class="inline-grid">'
    +'<div><label for="wf-id">Schedule ID</label><input id="wf-id" name="schedule_id" required pattern="[A-Za-z0-9._-]+" placeholder="pi-health-check"></div>'
    +'<div><label for="wf-node">Worker</label><select id="wf-node" name="target_node">'+workerOpts+'</select></div>'
    +'<div><label for="wf-cmd">Command</label><input id="wf-cmd" name="command" required placeholder="uptime"></div>'
    +'<div><label for="wf-int">Interval (s)</label><input id="wf-int" type="number" name="interval_seconds" min="60" max="2592000" value="3600"></div>'
    +'<div><button class="primary" name="action" value="create">Create schedule</button></div></form></section>';
  const body=ownerNavigation+(notice?'<p class="admin-feedback" role="status">'+escapeHtml(notice)+'</p>':'')
    +createForm
    +(schedules.length?'<div class="console-table-wrap"><table class="console-table"><thead><tr><th>Schedule ID</th><th>Worker</th><th>Operation</th><th>Interval</th><th>Next run</th><th>Last run</th><th>Status</th><th>Action</th></tr></thead><tbody>'+rows+'</tbody></table></div>':'<p class="empty-state">No workflow schedules persisted on Oracle yet.</p>');
  ownerPage(ctx,{title:'Workflows & schedules',subtitle:'Central Oracle workflow scheduling; due schedules enqueue even when workers are offline.',body});
}
async function browserPage(ctx,notice=''){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const data=await paiApi('/v1/browser/sessions?include_inactive=true');
  const sessions=data?.sessions||[];
  const workers=data?.graphical_workers||[];
  const workerCards=workers.map(w=>'<article class="console-card"><h3>'+escapeHtml(w.node_id)+' '+statusPill(w.status)+'</h3><p>Desktop: '+escapeHtml(w.desktop_session||'unknown')+' · Browser: '+escapeHtml(w.browser_binary||'unavailable')+'</p></article>').join('');
  const sessionCards=sessions.map(s=>'<article class="console-card"><h3>'+escapeHtml(s.browser)+' · '+escapeHtml(s.profile_label)+' '+statusPill(s.status)+'</h3><p class="mono">'+escapeHtml(s.session_id)+'</p><p>Node: '+escapeHtml(s.node_id)+' · Expires: '+escapeHtml(s.expires_at)+'</p><p>Permissions: '+escapeHtml((s.permissions||[]).join(', ')||'None')+'</p>'+(s.status==='active'?'<form method="post" action="/pi/auth/browser"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="session_id" value="'+escapeHtml(s.session_id)+'"><div class="actions"><button class="secondary" name="action" value="revoke">Disconnect &amp; revoke</button></div></form>':'')+'</article>').join('');
  const body=ownerNavigation+(notice?'<p class="admin-feedback" role="status">'+escapeHtml(notice)+'</p>':'')
    +'<section><h2>Graphical workers</h2>'+(workers.length?'<div class="console-grid">'+workerCards+'</div>':'<p class="empty-state">No graphical workers reported.</p>')+'</section>'
    +'<section><h2>Authorized browser sessions</h2>'+(sessions.length?'<div class="console-grid">'+sessionCards+'</div>':'<p class="empty-state">No active consent-based browser sessions. Install the Coneale Browser Bridge extension to connect a tab.</p>')+'</section>';
  ownerPage(ctx,{title:'Browser sessions',subtitle:'Explicit, consent-based browser connections and Wayland worker availability.',body});
}
async function gatewayPage(ctx,notice='',issued=null){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const section=ctx.params?.section||'overview';
  if(!gatewaySections.includes(section)){ctx.status=404;return;}
  const operations={providers:'providers',models:'models',routes:'routes',keys:'keys',usage:'usage',failures:'failures',health:'health',releases:'release'};
  const status=section==='overview'?await paiApi('/v1/gateway/status'):null;
  const result=operations[section]?await gatewayManagement(operations[section]):null;
  const body=ownerNavigation+renderGatewaySettings(status,{section,result,notice,issued});
  ownerPage(ctx,{title:'Coneale Gateway',subtitle:'Settings',body});
}
async function settingsPage(ctx){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const [depsData,diagData]=await Promise.all([paiApi('/v1/deployments?limit=8'),paiApi('/v1/diagnostics')]);
  const depRows=(depsData?.deployments||[]).map(d=>'<li><span class="mono">'+escapeHtml(String(d.release||d.revision||d.task_id))+'</span> · '+statusPill(d.status)+' · '+escapeHtml(d.completed_at||d.created_at||'')+'</li>').join('');
  const warnRows=(diagData?.findings||[]).slice(0,8).map(f=>'<li>'+statusPill(f.category)+' '+escapeHtml(f.component+': '+f.detail)+'</li>').join('');
  const body=ownerNavigation+'<section><h2>Coneale Gateway</h2><p>Manage the inference component without changing controller identity or execution settings.</p><a href="/pi/auth/settings/gateway">Open Gateway settings</a></section><div class="console-grid">'
    +'<article class="console-card"><h2>Platform revision &amp; placement</h2><dl><dt>Auth &amp; Console</dt><dd>owner-controls-v9</dd><dt>Default placement</dt><dd>auto (prefers eligible pi5; falls back to compatible online workers without moving pinned tasks)</dd><dt>Control-plane DB</dt><dd class="mono">/var/lib/pai-api/control-plane.sqlite3</dd><dt>MCP registry</dt><dd class="mono">/var/lib/hermes-auth/coneale-mcp-registry.enc</dd><dt>Oracle / Pi backups</dt><dd class="mono">/var/backups/hermes-owner-controls* · /var/backups/coneale/</dd></dl></article>'
    +'<article class="console-card"><h2>Deployment history</h2>'+(depRows?'<ul>'+depRows+'</ul>':'<p>No deployments recorded.</p>')+'</article>'
    +'<article class="console-card"><h2>Diagnostics &amp; worker enrollment</h2>'+(warnRows?'<ul>'+warnRows+'</ul>':'<p>No open warnings.</p>')+'<p>Linux enrollment: <span class="mono">deployment/install/provision-linux-worker.sh</span> · Windows: <span class="mono">deployment/install/enroll-windows-worker.ps1</span>.</p></article>'
    +'</div>';
  ownerPage(ctx,{title:'Platform settings &amp; infrastructure',subtitle:'Execution placement policy, deployment revisions, backups, and diagnostics.',body});
}
router.get('/auth/overview',overviewPage);
router.get('/auth/nodes',nodesPage);
router.post('/auth/nodes',async ctx=>{
 if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
 const sshAction=String(ctx.request.body?.action||'');
 if(['ssh-configure','ssh-validate','ssh-remove'].includes(sshAction)){
  const target=String(ctx.request.body?.target||'');
  if(!/^[A-Za-z0-9._-]{1,80}$/.test(target)){ctx.status=400;return;}
  const base='/v1/ssh-nodes/'+encodeURIComponent(target);
  let result;
  if(sshAction==='ssh-configure'){
   const clients=String(ctx.request.body?.clients||'').split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
   result=await paiApi(base,'PUT',{label:String(ctx.request.body?.label||''),policy:String(ctx.request.body?.policy||''),enabled:ctx.request.body?.enabled==='yes',allowed_client_ids:clients});
  }else if(sshAction==='ssh-validate')result=await paiApi(base+'/validate','POST',{});
  else result=await paiApi(base+'/remove','POST',{confirm_target:String(ctx.request.body?.confirm_target||'')});
  if(!result){ctx.status=409;ctx.body='SSH registration operation was not confirmed. Check policy, pinned configuration, access and confirmation; nothing is assumed successful.';return;}
  await audit(db,'owner_'+sshAction,process.env.HERMES_OWNER_USER_ID,target,'success',requestId(ctx));
  ctx.redirect('/pi/auth/nodes?notice='+encodeURIComponent(sshAction==='ssh-validate'?'SSH check: '+result.health:'SSH registration updated. Device and enrollment unchanged.'));ctx.status=303;return;
 }
 const nodeId=String(ctx.request.body?.node_id||'');
 if(['remove','revoke'].includes(ctx.request.body?.action)){
  if(!/^[A-Za-z0-9._-]{1,80}$/.test(nodeId)||ctx.request.body?.confirm!=='yes'){ctx.status=400;return;}
  const node=await paiApi('/v1/nodes/'+encodeURIComponent(nodeId));
  if(!node){ctx.status=404;ctx.body='Execution node not found. Nothing was removed.';return;}
  if(node.tier==='control_plane'||node.tier==='primary_worker'||node.execution_role==='control_plane'||['oracle','control-plane','pi5'].includes(nodeId)){ctx.status=403;ctx.body='Protected primary-worker or control-plane registrations cannot be changed here.';return;}
  const permanent=ctx.request.body.action==='remove';
  if(permanent&&ctx.request.body.confirm_node_id!==nodeId){ctx.status=400;ctx.body='Type the exact node ID to confirm removal.';return;}
  const removed=await paiApi('/v1/nodes/'+encodeURIComponent(nodeId)+(permanent?'/remove':'/revoke'),'POST',permanent?{confirm_node_id:nodeId}:{});
  if(removed?.status!==(permanent?'removed':'revoked')){ctx.status=503;ctx.body=permanent?'Registry removal was refused or unconfirmed. Check active tasks, protected status and the exact confirmation.':'Access revocation was refused or unconfirmed. Refresh inventory and check active tasks.';return;}
  await audit(db,permanent?'owner_node_remove':'owner_node_revoke',process.env.HERMES_OWNER_USER_ID,nodeId,'success',requestId(ctx));
  ctx.redirect('/pi/auth/nodes?notice='+encodeURIComponent('Registration '+nodeId+(permanent?' permanently removed.':' access revoked; registry retained.')+' Machine not shut down or erased.'));ctx.status=303;return;
 }
 if(ctx.request.body?.node_id!=='lightning-01'||ctx.request.body?.action!=='stop'||ctx.request.body?.confirm!=='yes'){ctx.status=400;return;}
 const result=await paiApi('/v1/tasks','POST',{target_node:'lightning-01',operation:'node_lifecycle',payload:{action:'stop'},timeout_seconds:300,allow_offline_queue:true,reason:'Owner requested Lightning provider shutdown',expected_consequences:'Interrupts active workloads and asks Lightning to stop the Studio. Completion requires provider confirmation.'});
 if(!result?.task_id){ctx.status=503;ctx.body='Lifecycle request was not accepted. No shutdown is confirmed.';return;}
 await audit(db,'owner_lightning_stop_request',process.env.HERMES_OWNER_USER_ID,null,'submitted',requestId(ctx));
 ctx.redirect('/pi/auth/tasks?task_id='+encodeURIComponent(result.task_id));ctx.status=303;
});
router.get('/auth/cloud/node-metrics',async ctx=>{
  if(!adminActive(ctx)){ctx.status=401;return;}
  const node=String(ctx.query?.node||'').trim();
  const windowKey=String(ctx.query?.window||'1h');
  if(!/^[a-zA-Z0-9._-]{1,80}$/.test(node)||!['1h','6h','24h','7d'].includes(windowKey)){ctx.status=400;ctx.body={error:'Invalid node or telemetry window.'};return;}
  const result=await paiApi('/v1/nodes/'+encodeURIComponent(node)+'/metrics?window='+windowKey);
  ctx.set('Cache-Control','no-store');
  ctx.body=result||{node_id:node,window:windowKey,metrics:[],sample_count:0,telemetry_available:false,message:'Telemetry API unavailable.'};
});
router.get('/auth/cloud',ctx=>cloudPage(ctx));
router.post('/auth/cloud',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  const provider=String(ctx.request.body?.provider||'').replace(/[^a-z0-9-]/g,'');
  const returnToConnections=ctx.request.body?.return_to==='connections';
  const renderResult=message=>returnToConnections?connectionsPage(ctx,message):cloudPage(ctx,message);
  if(ctx.request.body?.action==='sync'&&provider){
    const res=await paiApi('/v1/cloud/providers/'+encodeURIComponent(provider)+'/sync','POST');
    return renderResult(res?'Synced '+provider+' ('+(res.resources_synced??0)+' resources).':'Cloud sync failed. Check owner permission and central Oracle credentials.');
  }
  if(ctx.request.body?.action==='connect'&&provider){
    const body={
      account_id:String(ctx.request.body?.account_id||'').trim()||null,
      account_name:String(ctx.request.body?.account_name||'').trim()||null,
      credential_path:String(ctx.request.body?.credential_path||'').trim()||null,
    };
    const res=await paiApi('/v1/cloud/providers/'+encodeURIComponent(provider)+'/connect','POST',body);
    return renderResult(res?'Configured '+provider+' -> '+res.auth_state+(res.error?': '+res.error:''):'Provider authentication/configuration failed. Check the central credential path, file permissions and owner/deploy scope.');
  }
  if(ctx.request.body?.action==='revoke'&&provider){
    const res=await paiApi('/v1/cloud/providers/'+encodeURIComponent(provider)+'/revoke','POST');
    return renderResult(res?'Revoked '+provider+' connection.':'Provider revocation unavailable.');
  }
  ctx.redirect('/pi/auth/cloud');ctx.status=303;
});
router.get('/auth/tasks',ctx=>tasksPage(ctx));
router.post('/auth/tasks',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  const taskId=String(ctx.request.body?.task_id||'').replace(/[^a-zA-Z0-9_-]/g,'');
  if(ctx.request.body?.action==='cancel'&&taskId){
    const res=await paiApi('/v1/tasks/'+encodeURIComponent(taskId)+'/cancel','POST');
    return tasksPage(ctx,res?'Task '+taskId+' -> '+res.status:'Cancellation rejected or unavailable.');
  }
  ctx.redirect('/pi/auth/tasks');ctx.status=303;
});
router.get('/auth/workflows',ctx=>workflowsPage(ctx));
router.post('/auth/workflows',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  const action=String(ctx.request.body?.action||'');
  if(action==='cancel'){
    const sid=String(ctx.request.body?.schedule_id||'').replace(/[^A-Za-z0-9._-]/g,'');
    const res=sid?await paiApi('/v1/workflows/schedules/'+encodeURIComponent(sid)+'/cancel','POST'):null;
    return workflowsPage(ctx,res?'Cancelled schedule '+sid:'Schedule cancellation failed or unavailable.');
  }
  if(action==='create'){
    const sid=String(ctx.request.body?.schedule_id||'').replace(/[^A-Za-z0-9._-]/g,'');
    const node=String(ctx.request.body?.target_node||'pi5').replace(/[^a-zA-Z0-9._-]/g,'');
    const cmd=String(ctx.request.body?.command||'').trim();
    const interval=Math.max(60,Math.min(2592000,Number(ctx.request.body?.interval_seconds||3600)));
    const res=(sid&&cmd)?await paiApi('/v1/workflows/schedules','POST',{schedule_id:sid,target_node:node,operation:'exec',payload:{argv:cmd.split(/\s+/)},interval_seconds:interval}):null;
    return workflowsPage(ctx,res?'Saved schedule '+res.schedule_id+' (next run '+res.next_run_at+').':'Could not create schedule; ensure valid ID, command, and worker target.');
  }
  ctx.redirect('/pi/auth/workflows');ctx.status=303;
});
router.get('/auth/browser',ctx=>browserPage(ctx));
router.post('/auth/browser',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  const sessionId=String(ctx.request.body?.session_id||'').replace(/[^a-zA-Z0-9_-]/g,'');
  if(ctx.request.body?.action==='revoke'&&sessionId){
    const res=await paiApi('/v1/browser/sessions/'+encodeURIComponent(sessionId)+'/revoke','POST');
    return browserPage(ctx,res?'Browser session revoked.':'Could not revoke browser session.');
  }
  ctx.redirect('/pi/auth/browser');ctx.status=303;
});
router.get('/auth/gateway',ctx=>{ctx.redirect('/pi/auth/settings/gateway');ctx.status=303;});
router.get('/auth/settings/gateway',ctx=>gatewayPage(ctx));
router.get('/auth/settings/gateway/:section',ctx=>gatewayPage(ctx));
router.post('/auth/settings/gateway',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  let command;
  try{command=gatewayForm(ctx.request.body);}catch{ctx.status=400;ctx.body='Invalid Gateway operation or missing confirmation';return;}
  const result=await gatewayManagement(command.action,command.payload);
  await audit(db,'owner_gateway_'+command.action,process.env.HERMES_OWNER_USER_ID,null,result.ok?'success':'failed',requestId(ctx));
  ctx.params={section:command.action.startsWith('provider')||command.action==='test'?'providers':command.action.startsWith('route')?'routes':'keys'};
  // No persistent storage of issued API keys in the auth server; no redirect that would lose the one-time secret.
  await gatewayPage(ctx,result.ok?'Gateway operation completed. Verify affected clients before removing their previous configuration.':result.error,command.action==='keyCreate'&&result.ok?result.data:null);
  if(!result.ok)ctx.status=result.status>=500?503:400;
});
router.get('/auth/settings',settingsPage);
router.get('/auth/skills',skillsPage);
async function connectionsPage(ctx,notice='',preview=[],nativePreview=null,nativeNotice='',previewUrl='',manualAuth=false,failed=false,oauthState=null){
  if(!adminActive(ctx)){ctx.redirect('/pi/auth/sessions');return;}
  const [overview,skills,entries,nativeData,grants,beeperHealth,cloudSummary,cliStatus,nodeInventory]=await Promise.all([
    overviewSections(),sharedSkills(),mcpRegistry?.adminList().catch(()=>null),nativeRequest({operation:'list'}).catch(()=>null),
    listGrants(db,process.env.HERMES_OWNER_USER_ID).catch(()=>[]),mcpApi('/beeper/health'),paiApi('/v1/cloud/summary'),
    paiApi('/v1/cloud/cli-status?run_auth_check=true'),paiApi('/v1/nodes')
  ]);
  const cliRows=cliStatus?.control_plane_clis||[];
  const instaboxNode=(nodeInventory?.nodes||[]).find(n=>n.node_id==='instabox');
  const cliForProvider={neon:'neonctl',turso:'turso',cloudflare:'wrangler',github:'gh',render:'render',vercel:'vercel',lightning:'lightning'};
  const serviceProviders=(cloudSummary?.providers||[]).filter(p=>!['oci','gcp'].includes(p.provider));
  const builtinPanel='<section class="panel"><h2>Core &amp; provider integrations</h2><div class="console-grid">'
    +'<article class="console-card"><h3>Beeper (Oracle VM) '+(beeperHealth?statusPill(beeperHealth.state):statusPill('unknown'))+'</h3>'
    +'<p>Latency: '+escapeHtml(beeperHealth?.latency_ms!=null?beeperHealth.latency_ms+' ms':'Unknown')+' · Accounts: '+escapeHtml(String(beeperHealth?.account_count??'Unknown'))+'</p>'
    +'<p class="hint">'+escapeHtml(beeperHealth?.last_error||'Scoped forced-command REST/CLI bridge independent of Pi.')+'</p>'
    +'<form method="post" action="/pi/auth/connections"><input type="hidden" name="csrf" value="{{CSRF}}"><button class="secondary" name="operation" value="beeper-probe">Probe Beeper health</button></form></article>'
    +'<article class="console-card"><h3>Monid MCP '+statusPill(entries?.some(e=>String(e.url||'').includes('monid.ai'))?'connected':'available_to_connect')+'</h3>'
    +'<p class="mono">https://mcp.monid.ai/v1</p><p>Supports MCP OAuth PKCE via Clerk discovery.</p>'
    +'<form method="post" action="/pi/auth/connections"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="url" value="https://mcp.monid.ai/v1"><button class="secondary" name="operation" value="discover">Connect Monid</button></form></article>'
    +'<article class="console-card"><h3>InstaBox account &amp; execution node</h3>'
    +'<p>'+statusPill(instaboxNode?.status||'not_enrolled')+' '+escapeHtml(instaboxNode?.hostname||'No enrolled worker reported')+'</p>'
    +'<p class="hint">'+(instaboxNode?.last_seen?'Last worker heartbeat: '+escapeHtml(instaboxNode.last_seen):'No worker heartbeat has been received.')+'</p>'
    +'<p>Account OAuth and the hosted MCP connection are different. InstaBox supports Public OAuth apps with PKCE. Register the app in the InstaBox dashboard, add the exact redirect URI below, and request only <span class="mono">machines:read machines:write</span>.</p>'
    +'<p><a href="https://dashboard.instabox.sh/settings/oauth-apps" rel="noopener noreferrer">Create / manage InstaBox OAuth app</a></p>'
    +'<p class="hint">Redirect URI: <code>https://ai.bchbenjamin.in/pi/auth/connections/oauth/callback</code></p>'
    +'<p class="hint">The OAuth app client ID starts with <span class="mono">ibapp_</span>. Coneale must be configured with that public client ID before it can start the account authorization redirect. No client ID is currently configured, so no fake Connect button is shown.</p>'
    +'<p>The separate hosted MCP endpoint <span class="mono">api.instabox.sh/mcp</span> uses an <span class="mono">ibk_...</span> API credential. Configure that only if you want its MCP tools.</p>'
    +'<p class="hint">The existing <span class="mono">instabox</span> execution worker is offline. Once account OAuth is configured, Coneale can inspect and start the registered machine; the running Coneale worker and Tailscale agent must still reconnect and send a heartbeat. Account authorization alone does not enroll a new node.</p></article>'
    +'</div></section>';
  const nativePanel=renderNative(nativeData,nativePreview,nativeNotice,{showAdd:!!nativeNotice});
  const cloudProviderPanel='<section id="cloud-integrations"><h2>Cloud and developer services</h2><p class="hint">CLI-backed services are authenticated on the Oracle host over SSH. This page reports their state; it does not pretend to perform a remote CLI login.</p><p><a href="/pi/auth/connections?refresh-cli=1">Refresh Oracle CLI status</a></p><div class="console-grid">'
    +serviceProviders.map(p=>{
      const cliName=cliForProvider[p.provider];
      if(cliName){
        const cli=cliRows.find(row=>row.cli===cliName);
        const message=cli?.status==='operational'?'Authenticated and operational on the Oracle control-plane host.':cli?.status==='unauthenticated'?'Installed, but not authenticated. Sign in on Oracle through your authorized SSH session, then refresh status.':cli?.status==='missing'?'Not installed on the Oracle control-plane host. Install and authenticate it there only when needed.':cli?.status==='insufficient_permissions'?'The Oracle CLI session lacks required permissions. Correct them on the host.':'Oracle-side CLI state is unavailable.';
        return '<article class="console-card provider-connection-card"><h3>'+escapeHtml(p.display_name||p.provider)+' '+statusPill(cli?.status||'unknown')+'</h3><p>Oracle control-plane CLI: <span class="mono">'+escapeHtml(cliName)+'</span></p><p>'+escapeHtml(message)+'</p><p class="hint">'+escapeHtml(cli?.detail||'No CLI diagnostics returned.')+'</p>'+(cli?.version?'<p class="hint">Version: '+escapeHtml(cli.version)+'</p>':'')+'</article>';
      }
      return '<article class="console-card provider-connection-card"><h3>'+escapeHtml(p.display_name||p.provider)+' '+statusPill(p.auth_state)+'</h3>'
      +'<p>Account: '+escapeHtml(p.account_name||p.account_id||'Not configured')+'</p>'
      +(p.error?'<p class="hint">'+escapeHtml(p.error)+'</p>':'')
      +'<form method="post" action="/pi/auth/cloud"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="provider" value="'+escapeHtml(p.provider)+'"><input type="hidden" name="return_to" value="connections">'
      +'<label>Account name <input name="account_name" maxlength="128" value="'+escapeHtml(p.account_name||'')+'" placeholder="Optional display name"></label>'
      +'<label>Account / project ID <input name="account_id" maxlength="128" value="'+escapeHtml(p.account_id||'')+'" placeholder="Optional account or project ID"></label>'
      +'<label>Credential file path <input name="credential_path" maxlength="256" value="'+escapeHtml(p.config?.credential_path||'')+'" placeholder="/etc/personal-ai/cloud/provider-token"></label>'
      +'<p class="hint">Credential paths are read by the Oracle API. Do not paste secrets here; store the secret in the protected Oracle credential directory first.</p>'
      +'<div class="actions"><button class="primary" name="action" value="connect">Authenticate / configure</button><button class="secondary" name="action" value="sync">Test &amp; sync</button><button class="secondary" name="action" value="revoke">Revoke</button></div></form></article>';
    }).join('')
    +'</div></section>';
  const clientLabel=id=>{try{const host=new URL(id).hostname.replace(/^www\./,'');if(/chatgpt\.com$/.test(host))return 'ChatGPT';if(/claude\.ai$/.test(host))return 'Claude';if(/gemini\.google\.com$/.test(host))return 'Gemini';return host;}catch{return 'Connected application';}};
  if(!entries)return ownerPage(ctx,{title:'Integrations',body:ownerNavigation+cloudProviderPanel+'<section id="integrations"><h2>Integrations</h2><p role="alert">The central encrypted integration registry is unavailable. Existing sessions are preserved.</p></section><details class="advanced-admin"><summary>Existing runtime sessions</summary>'+nativePanel+'</details><details class="advanced-admin"><summary>System overview and shared skills</summary>'+overview+skills+'</details>'});
  const rows=entries.map(r=>{let provider='MCP integration',host='';try{host=new URL(r.url).hostname.replace(/^www\./,'');provider=host;}catch{}const last=r.last_success_at?'Last successful connection '+r.last_success_at:r.last_error?'Needs attention · '+r.last_error:'Not connected yet';return '<article class="integration-row"><div class="integration-mark" aria-hidden="true">'+escapeHtml((host.split('.')[0]||'M').slice(0,2).toUpperCase())+'</div><div class="integration-summary"><h2>'+escapeHtml(provider)+'</h2><p>'+escapeHtml(r.url)+'</p><p><span class="status-dot '+(r.enabled?'is-enabled':'is-disabled')+'"></span>'+(r.enabled?'Enabled':'Disabled')+' · '+r.tools.length+' tools · '+r.clients.length+' clients · '+(r.credential_configured?'Provider credential stored':'No bearer credential stored')+'</p><p class="integration-health">'+escapeHtml(last)+'</p></div><details><summary>Permissions and diagnostics</summary><ul>'+r.tools.map(t=>'<li>'+escapeHtml(t.name)+' · '+(t.read_only?'read-capable':'write requires review')+'</li>').join('')+'</ul>'+r.clients.map(client=>'<section class="client-permissions"><h3>'+escapeHtml(clientLabel(client.client))+'</h3><form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="name" value="'+escapeHtml(r.name)+'"><input type="hidden" name="client" value="'+escapeHtml(client.client)+'"><input type="hidden" name="operation" value="grant"><div class="integration-tool-grants">'+r.tools.map(t=>'<label><input type="checkbox" name="read" value="'+escapeHtml(t.name)+'" '+((client.read_tools||[]).includes(t.name)?'checked':'')+' '+(!t.read_only?'disabled':'')+'> Read · '+escapeHtml(t.name)+'</label><label><input type="checkbox" name="write" value="'+escapeHtml(t.name)+'" '+((client.write_tools||[]).includes(t.name)?'checked':'')+'> Write · '+escapeHtml(t.name)+'</label>').join('')+'</div><label class="write-review"><input type="checkbox" name="write_ack" value="yes"> Confirm reviewed write permissions</label><label class="write-review"><input type="checkbox" name="use_owner_credential" value="yes" '+(client.uses_owner_credential?'checked':'')+'> Allow this client to use the owner-authorized provider session</label><button class="secondary">Save '+escapeHtml(clientLabel(client.client))+' access</button></form></section>').join('')+'</details>'
    +'</p><form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}">'
    +'<input type="hidden" name="name" value="'+escapeHtml(r.name)+'"><div class="actions">'
    +'<button class="secondary" name="operation" value="test">Test connection</button>'
    +'<button class="secondary" name="operation" value="'+(r.enabled?'disable':'enable')+'">'+(r.enabled?'Disable':'Enable')+'</button>'
    +'<button class="secondary" name="operation" value="remove">Remove</button></div></form></article>';}).join('');
  const clientRows=[...new Map(grants.filter(row=>row.status==='active').map(row=>{const host=(()=>{try{return new URL(row.client).hostname.replace(/^www\./,'');}catch{return '';}})();const label=/chatgpt\.com$/.test(host)?'ChatGPT':/claude\.ai$/.test(host)?'Claude':/gemini\.google\.com$/.test(host)?'Gemini':host||'Connected application';return [row.client,{id:row.client,label}];})).values()];
  const oauthRefField=oauthState?.oauthRef?'<input type="hidden" name="oauth_ref" value="'+escapeHtml(oauthState.oauthRef)+'">':'';
  const tokenField=oauthState?.tokenRef?'<input type="hidden" name="token_ref" value="'+escapeHtml(oauthState.tokenRef)+'">':'';
  const results=preview.length?'<section class="integration-review"><h2>Review discovered tools</h2><p>Annotations are advisory. Select capabilities and clients explicitly.</p><form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="url" value="'+escapeHtml(previewUrl)+'">'+oauthRefField+tokenField+'<fieldset><legend>Available authorized clients</legend>'+(clientRows.map(c=>'<div class="integration-client-row"><label class="integration-client"><input type="checkbox" name="client" value="'+escapeHtml(c.id)+'"> '+escapeHtml(c.label)+'</label><label class="integration-client"><input type="checkbox" name="credential_client" value="'+escapeHtml(c.id)+'"> Use owner-authorized provider session</label></div>').join('')||'<p>No active client grants are available. Authorize a client in Connected sessions first.</p>')+'</fieldset><p class="hint">Each client receives an independent tool allowlist. Upstream credentials are used only for clients you explicitly authorize.</p><div class="permission-presets" role="group" aria-label="Tool permission presets"><button type="button" data-permission-preset="read" aria-pressed="false">Read-only access</button><button type="button" data-permission-preset="read-write" aria-pressed="false">Read and write access</button><button type="button" data-permission-preset="custom" aria-pressed="false">Custom selection</button></div><p class="selection-count" role="status" aria-atomic="true"></p><ul class="integration-tools">'+preview.map(t=>'<li><div><strong>'+escapeHtml(t.name)+'</strong><p>'+escapeHtml(t.description||'No description supplied.')+'</p><details><summary>Input schema</summary><pre>'+escapeHtml(JSON.stringify(t.inputSchema,null,2))+'</pre></details></div><label><input type="checkbox" data-read-only="'+(t.read_only?'true':'false')+'" name="tool" value="'+escapeHtml(t.name)+'"> Include</label><label><input type="checkbox" name="write" value="'+escapeHtml(t.name)+'" '+(t.read_only?'disabled':'')+'> Allow write</label></li>').join('')+'</ul><label class="write-review"><input type="checkbox" name="write_ack" value="yes"> I reviewed the selected write tools and their effects.</label><button class="primary" name="operation" value="add">Save integration permissions</button></form></section>':'';
  const connectForm='<section class="integration-connect"><h2>Connect an integration</h2><p>Discover tools first. You’ll choose which clients can use them before saving.</p><form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><label for="integration-url">MCP server URL</label><input id="integration-url" type="url" name="url" required maxlength="2048" placeholder="https://service.example/mcp"><button class="primary" name="operation" value="discover">Discover tools</button></form></section>';
  const oauthAction=oauthState?.oauthSupported?'<form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="url" value="'+escapeHtml(previewUrl||'')+'"><button class="primary" name="operation" value="oauth-start">Authorize with provider (OAuth)</button></form>':'';
  const authFallback=manualAuth?'<section class="integration-auth-fallback"><h2>Provider requires authorization</h2><p>Coneale detected an unauthenticated response. '+(oauthState?.oauthSupported?'Continue with OAuth PKCE authorization below, or enter a provider-issued bearer credential if applicable.':'Enter a provider-issued bearer API key (for example an InstaBox key) or initiate OAuth if supported.')+'</p>'+oauthAction+'<form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="url" value="'+escapeHtml(previewUrl||'')+'"><label for="integration-token-fallback">Provider bearer credential</label><input id="integration-token-fallback" type="password" name="token" autocomplete="off" maxlength="2048"><button class="secondary" name="operation" value="discover">Retry discovery</button></form></section>':'';
  const migrateForm=(nativeData?.connections?.length)?'<form method="post" action="'+connectionsPath+'"><input type="hidden" name="csrf" value="{{CSRF}}"><button class="secondary" name="operation" value="migrate-native">Migrate compatible native sessions to central registry</button></form>':'';
  const legacyNative=(nativeNotice||nativeData?.connections?.length)?'<details class="advanced-admin legacy-native-integrations"><summary>Existing Hermes runtime connections · migration pending</summary><p>These prior sessions are retained until their provider credentials and permissions can be safely moved into the central registry.</p>'+migrateForm+nativePanel+'</details>':'';
  const feedback=notice?'<p class="admin-feedback" role="'+(failed||manualAuth?'alert':'status')+'">'+escapeHtml(notice)+'</p>':'';
  const setup=results||authFallback
    ? results+authFallback+'<a href="'+connectionsPath+'">Use a different server URL</a>'
    : connectForm;
  ownerPage(ctx,{title:'Integrations',body:ownerNavigation+feedback+builtinPanel+cloudProviderPanel+setup+'<section id="integrations" class="integration-list"><h2>Connected integrations</h2>'+(rows||'<p>No integrations connected.</p>')+'</section>'+legacyNative+'<details class="advanced-admin"><summary>System overview and shared skills</summary>'+overview+skills+'</details>'});
}
router.get('/auth/connections',ctx=>{
  if(ctx.query.view==='overview')return overviewPage(ctx);
  if(ctx.query.view==='skills')return skillsPage(ctx);
  return connectionsPage(ctx);
});
router.get('/auth/connections/oauth/callback',async ctx=>{
  ctx.set('Cache-Control','no-store');
  ctx.set('Referrer-Policy','no-referrer');
  if(!adminActive(ctx))return adminPage(ctx,'Sign in to complete the provider authorization.',401);
  prunePendingOAuth();
  const state=String(ctx.query.state||'');
  const code=String(ctx.query.code||'');
  const err=String(ctx.query.error||'');
  const flow=pendingMcpOAuthFlows.get(state);
  pendingMcpOAuthFlows.delete(state);
  if(!flow||!state||flow.ownerId!==process.env.HERMES_OWNER_USER_ID||!!code===!!err){
    return connectionsPage(ctx,'Provider authorization expired or did not match this session. Start again.',[],null,'','',false,true);
  }
  if(err){
    return connectionsPage(ctx,'Provider declined authorization.',[],null,'',flow.url,true,true,{oauthSupported:true});
  }
  try{
    const tokens=await exchangeCodeForTokens(flow.meta,flow.client,code,flow.pkce.codeVerifier,CENTRAL_OAUTH_CALLBACK);
    const preview=await mcpRegistry.preview(flow.url,tokens.access_token);
    const oauthRef=randomBytes(16).toString('hex');
    pendingMcpOAuthTokens.set(oauthRef,{
      url:flow.url,
      oauth:{meta:flow.meta,client:flow.client,...tokens},
      expiresAt:Date.now()+600000,
    });
    return connectionsPage(ctx,preview.length?'OAuth authorized and tools discovered. Select clients and permissions to save.':'OAuth authorized, but no tools were advertised.',preview,null,'',flow.url,false,false,{oauthRef});
  }catch{
    return connectionsPage(ctx,'Provider token exchange or tool discovery failed. Retry authorization.',[],null,'',flow.url,true,true,{oauthSupported:true});
  }
});
router.get('/auth/connections/callback/:name',async ctx=>{
  ctx.set('Cache-Control','no-store');
  ctx.set('Referrer-Policy','no-referrer');
  ctx.type='text/plain';
  try{
    const body=callbackRequest(ctx.params.name,ctx.query);
    await nativeRequest(body);
    ctx.body='Authorization callback received. Return to Coneale and check the connection status.';
  }catch{
    ctx.status=400;ctx.body='Authorization expired or rejected. Return to Coneale and start again.';
  }
});
router.post('/auth/connections',async ctx=>{
  if(!adminActive(ctx)||!adminSameOrigin(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf)){ctx.status=403;return;}
  const form=ctx.request.body||{};
  if(String(form.operation||'').startsWith('native-')){
    try{
      const request=nativeForm(form);
      if(request.operation==='create'){
        const result=await startNativeConnection(request);
        await audit(db,'owner_native_mcp_create',process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
        if(result.url){ctx.set('X-Coneale-Provider-Authorization','1');ctx.redirect(result.url);ctx.status=303;return;}
        if(result.tools)return connectionsPage(ctx,'',[],{name:request.name,tools:result.tools});
        return connectionsPage(ctx,'',[],null,'Connection registered. Authorization is starting; check the provider authorization section.');
      }
      const result=await nativeRequest(request);
      await audit(db,'owner_native_mcp_'+request.operation,process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
      if(request.operation==='discover')return connectionsPage(ctx,'',[],{name:request.name,tools:result.tools});
      ctx.redirect(connectionsPath);ctx.status=303;return;
    }catch{return connectionsPage(ctx,'',[],null,'Native operation rejected or unavailable. Check authorization and current connector state.');}
  }
  if(form.operation==='beeper-probe'){
    const res=await mcpApi('/beeper/health?probe=1');
    return connectionsPage(ctx,res?`Beeper functional probe: ${res.state}${res.latency_ms!=null?` (${res.latency_ms} ms)`:''}.`:'Beeper health probe unavailable.');
  }
  if(!mcpRegistry){ctx.status=503;return;}
  if(!['discover','oauth-start','migrate-native','add','remove','test','enable','disable','grant'].includes(form.operation)){ctx.status=400;return;}
  try{
    if(form.operation==='oauth-start'){
      prunePendingOAuth();
      const targetUrl=String(form.url||'');
      const meta=await discoverOAuthMetadata(targetUrl);
      const client=await registerDynamicClient(meta,CENTRAL_OAUTH_CALLBACK);
      const pkce=createPkceChallenge();
      pendingMcpOAuthFlows.set(pkce.state,{
        url:targetUrl,meta,client,pkce,ownerId:process.env.HERMES_OWNER_USER_ID,expiresAt:Date.now()+600000,
      });
      const authUrl=buildAuthorizationUrl(meta,client,pkce,CENTRAL_OAUTH_CALLBACK);
      await audit(db,'owner_mcp_oauth_start',process.env.HERMES_OWNER_USER_ID,null,'started',requestId(ctx));
      ctx.set('X-Coneale-Provider-Authorization','1');
      ctx.redirect(authUrl);ctx.status=303;return;
    }
    if(form.operation==='migrate-native'){
      const nativeData=await nativeRequest({operation:'list'});
      const grants=await listGrants(db,process.env.HERMES_OWNER_USER_ID);
      const activeClients=[...new Set(grants.filter(g=>g.status==='active').map(g=>g.client))];
      const summary=await mcpRegistry.migrateNativeConnections(nativeData?.connections||[],activeClients);
      await audit(db,'owner_mcp_migrate_native',process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
      return connectionsPage(ctx,`Migrated ${summary.migrated.length} native integration(s); skipped ${summary.skipped.length}.`);
    }
    if(form.operation==='discover'){
      const suppliedToken=String(form.token||'');
      const preview=await mcpRegistry.preview(String(form.url||''),suppliedToken);
      let tokenRef='';
      if(suppliedToken){
        prunePendingOAuth();
        tokenRef=randomBytes(16).toString('hex');
        pendingMcpOAuthTokens.set(tokenRef,{url:String(form.url||''),token:suppliedToken,expiresAt:Date.now()+600000});
      }
      return connectionsPage(ctx,preview.length?'Discovery complete. Review permissions before saving.':'No tools found. Check the server URL and try again.',preview,null,'',String(form.url||''),false,false,tokenRef?{tokenRef}:null);
    }
    const name=String(form.name||'');
    if(form.operation==='grant'){
      const values=value=>Array.isArray(value)?value:typeof value==='string'&&value?[value]:[];
      await mcpRegistry.setGrant(name,String(form.client||''),values(form.read),values(form.write),form.write_ack==='yes',form.use_owner_credential==='yes');
      await audit(db,'owner_mcp_grant',process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
      ctx.redirect(connectionsPath);ctx.status=303;return;
    }
    if(form.operation==='test'){
      const unchanged=await mcpRegistry.test(name);
      return connectionsPage(ctx,unchanged?'The server responded and each authorized tool matches the reviewed schema.':'The server responded, but one or more authorized tools changed. Review the tools before using this connection.');
    }
    if(form.operation==='add'){
      prunePendingOAuth();
      const oauthRef=String(form.oauth_ref||'');
      const tokenRef=String(form.token_ref||'');
      const oauthEntry=oauthRef?pendingMcpOAuthTokens.get(oauthRef):null;
      const tokenEntry=tokenRef?pendingMcpOAuthTokens.get(tokenRef):null;
      if(oauthRef)pendingMcpOAuthTokens.delete(oauthRef);
      if(tokenRef)pendingMcpOAuthTokens.delete(tokenRef);
      await mcpRegistry.add({
        ...form,
        ...(oauthEntry?{oauth:oauthEntry.oauth,token:oauthEntry.oauth.access_token}:{}),
        ...(tokenEntry?{token:tokenEntry.token}:{}),
        clients:resolveDestination(form),
      });
    }
    else if(form.operation==='remove')await mcpRegistry.remove(name);
    else await mcpRegistry.setEnabled(name,form.operation==='enable');
    await audit(db,'owner_mcp_'+form.operation,process.env.HERMES_OWNER_USER_ID,null,'success',requestId(ctx));
    ctx.redirect(connectionsPath);ctx.status=303;
  }catch(error){
    const oauthRequired=form.operation==='discover'&&(error?.statusCode===401||String(error?.message||'').includes('Upstream HTTP 401'));
    if(oauthRequired){
      let oauthSupported=false;
      try{await discoverOAuthMetadata(String(form.url||''),error?.wwwAuthenticate||'');oauthSupported=true;}catch{}
      return connectionsPage(ctx,'This provider requires authorization. No integration was saved.',[],null,'',''+String(form.url||''),true,false,{oauthSupported});
    }
    return connectionsPage(ctx,'Connection unavailable, invalid, already registered or not eligible. No credentials are displayed.',[],null,'','',false,true);
  }
});

// External task approvals use the authenticated owner portal or a verified
// private Telegram callback. Telegram is a complete owner approval and does
// not prompt for an additional TOTP code.
const approvalTokenFile = process.env.PAI_APPROVAL_TOKEN_FILE;
const consoleTokenFile = process.env.PAI_CONSOLE_TOKEN_FILE;
let consoleApiToken = null;
if (consoleTokenFile) { try { consoleApiToken = (await readFile(consoleTokenFile, 'utf8')).trim(); } catch { console.warn(JSON.stringify({event:'console_token_unavailable'})); } }
let approvalBridge = null;
if(approvalTokenFile) try { approvalBridge = new ApprovalBridge({
  token:(await readFile(approvalTokenFile,'utf8')).trim(),
  botToken:process.env.PAI_APPROVAL_TELEGRAM_BOT_TOKEN_FILE ? (await readFile(process.env.PAI_APPROVAL_TELEGRAM_BOT_TOKEN_FILE,'utf8')).trim() : process.env.PAI_APPROVAL_TELEGRAM_BOT_TOKEN,
  chatId:process.env.PAI_APPROVAL_TELEGRAM_OWNER_CHAT,
  origin:new URL(issuer).origin,
  ...(testMode && process.env.PAI_TEST_APPROVAL_API_BASE ? {apiBase:process.env.PAI_TEST_APPROVAL_API_BASE} : {}),
}); } catch { console.warn(JSON.stringify({event:'approval_bridge_configuration_unavailable'})); }
function selection(query) {
  return validTask(query?.task) && validIntent(query?.intent)
    ? {task:query.task,intent:query.intent} : null;
}
function approvalLogin(ctx, selected, error='', status=200) {
  const hidden=selected ? '<input type="hidden" name="task" value="'+selected.task+'"><input type="hidden" name="intent" value="'+selected.intent+'">' : '';
  const body=loginBody('approval-manager',error)
    .replace('/pi/auth/interaction/approval-manager/login','/pi/auth/approvals/login')
    .replace('</form>',hidden+'</form>');
  return ownerPage(ctx,{title:'Task approvals',subtitle:'Current owner decisions are made with Approve or Reject on the original Telegram message. No browser step or authenticator code is required.',body,status});
}
router.get('/auth/approvals',async ctx=>{
  const selected=selection(ctx.query);
  if(!approvalBridge)return approvalFailure(ctx,'unavailable',selected,503);
  if(!approvalActive(ctx))return approvalLogin(ctx,selected);
  let tasks;
  try{tasks=await approvalBridge.pending();}catch{return approvalFailure(ctx,'unavailable',selected,503);}
  if(selected) tasks=tasks.filter(t=>t.task_id===selected.task);
  const cards=tasks.map(t=>{
    const id=escapeHtml(t.task_id), payload=escapeHtml(JSON.stringify(t.payload,null,2));
    const critical=t.approval_level!=='routine';
    const deploy=t.operation==='owner_maintenance';
    const action=deploy?'Telegram approval authorizes only this exact reviewed release; the constrained executor verifies the source, backs up current files and checks service health.':'Approval permits this exact task to execute.';
    return '<section class="panel"><h2>'+id+'</h2><p>Requester: '+escapeHtml(String(t.client_id))+'</p><p>Node: '+escapeHtml(String(t.target_node))+'</p><p>Operation: '+escapeHtml(String(t.operation))+'</p><p>Created: '+escapeHtml(String(t.created_at))+'</p><p>Reason: '+escapeHtml(String(t.approval_reason||'Not supplied'))+'</p><p>Risk: '+(critical?'High — may change system or application state.':'Moderate — bounded operation.')+'</p><p>Expected consequences: '+escapeHtml(String(t.approval_consequences||'Review the exact operation and payload.'))+'</p><pre class="approval-payload">'+payload+'</pre><p><strong>Awaiting your decision — not approved yet.</strong> Expires: '+escapeHtml(String(t.approval_expires_at||''))+'</p><p>'+action+'</p><p>Use the Approve or Reject buttons on the original Telegram message. This page is read-only.</p></section>';
  }).join('');
  ownerPage(ctx,{title:'Pending task approvals',subtitle:'Owner controls — decisions are task-specific.',body:(selected?'<p>Requested action: '+escapeHtml(selected.intent)+'</p>':'')+(cards||'<p>No matching pending tasks. It may already have been resolved.</p>')+'<p><a href="/pi/auth/approvals">All pending tasks</a></p><form method="post" action="/pi/auth/approvals/logout"><input type="hidden" name="csrf" value="{{CSRF}}"><button type="submit" class="secondary">Sign out of owner approvals</button></form>'});
});
router.post('/auth/approvals/login',async ctx=>{
  const selected=selection(ctx.request.body);
  if(!approvalBridge)return approvalFailure(ctx,'unavailable',selected,503);
  if(!sameOrigin(ctx))return approvalFailure(ctx,'origin',selected);
  if(!ownerCsrfMatches(ctx,ctx.request.body?.csrf))return approvalFailure(ctx,'csrf',selected);
  const owner=await authenticateOwner(ctx.request.body?.method,ctx.request.body?.email,ctx.request.body?.credential,requestId(ctx));
  if(!owner)return approvalLogin(ctx,selected,'Invalid credentials or too many attempts.',401);
  await recordOwnerLogin(owner,requestId(ctx));
  ctx.cookies.set(APPROVAL_COOKIE,String(Date.now()+APPROVAL_SESSION_MS),{signed:true,secure:true,httpOnly:true,sameSite:'strict',path:'/',maxAge:APPROVAL_SESSION_MS});
  ctx.redirect(selected?approvalPath(selected.task,selected.intent):'/pi/auth/approvals');ctx.status=303;
});
router.post('/auth/approvals/resolve',async ctx=>approvalFailure(ctx,'telegram_required',selection(ctx.request.body),410));

router.post('/auth/approvals/logout',ctx=>{
  if(!sameOrigin(ctx)||!approvalActive(ctx)||!ownerCsrfMatches(ctx,ctx.request.body?.csrf))return approvalFailure(ctx,'session',null);
  for(const cookie of [APPROVAL_COOKIE,ADMIN_COOKIE])ctx.cookies.set(cookie,null,{signed:true,secure:true,httpOnly:true,sameSite:'strict',path:'/'});
  ctx.redirect('/pi/auth/approvals');ctx.status=303;
});
// Local getUpdates relay only: do not mount it on the public OAuth router.
let sameBotRelay=null;
if(approvalBridge?.botToken&&approvalBridge?.chatId&&process.env.PAI_SAME_BOT_APPROVALS==='1'){
  void (async()=>{
    const relay=await initializeSameBotRelay({
      createRelay:()=>new SameBotRelay({bridge:approvalBridge,stateFile:'/var/lib/hermes-auth/same-bot-approvals.json'}),
      onRetry:attempt=>console.warn(JSON.stringify({event:'same_bot_approval_relay_retry',attempt})),
    });
    const listener=relay.server();
    await new Promise((resolve,reject)=>listener.once('error',reject).listen(18085,'127.0.0.1',resolve));
    sameBotRelay=relay;
    const tick=()=>relay.notify().catch(()=>console.warn(JSON.stringify({event:'same_bot_notice_retry'})));
    const timer=setInterval(tick,5000);timer.unref();void tick();
    console.log(JSON.stringify({event:'same_bot_approval_relay_ready'}));
  })().catch(()=>console.warn(JSON.stringify({event:'same_bot_approval_relay_unavailable',retry_exhausted_or_permanent_failure:true})));
}
metadataRouter.get('/.well-known/oauth-protected-resource/pi/mcp/mcp', (ctx) => {
  ctx.body = { resource, authorization_servers: [issuer], scopes_supported: PUBLIC_SCOPES, bearer_methods_supported: ['header'] };
});
metadataRouter.get('/.well-known/oauth-authorization-server/pi', (ctx) => {
  ctx.body = {
    issuer,
    authorization_endpoint: `${issuer}/auth`,
    token_endpoint: `${issuer}/token`,
    jwks_uri: `${issuer}/jwks`,
    revocation_endpoint: `${issuer}/token/revocation`,
    introspection_endpoint: `${issuer}/token/introspection`,
    response_types_supported: ['code'],
    grant_types_supported: ['authorization_code','refresh_token'],
    scopes_supported: allScopes,
    code_challenge_methods_supported: ['S256'],
    token_endpoint_auth_methods_supported: ['none','private_key_jwt','client_secret_basic'],
    authorization_response_iss_parameter_supported: true,
    client_id_metadata_document_supported: true,
  };
});
metadataRouter.get('/health', (ctx) => { ctx.body = { status:'ok', revision:'owner-controls-v8',same_bot_relay:!!sameBotRelay,same_bot_polling:!!sameBotRelay?.isReady(),mcp_registry_ready:!!mcpRegistry&&!!registryBroker?.listening }; });
app.use(async (ctx, next) => {
  await next();
  if (ctx.method === 'POST' && ctx.path === '/pi/token/revocation' && ctx.status < 400) {
    await invalidateApiIntrospectionCache();
  }
});
app.use(metadataRouter.routes());
app.use(metadataRouter.allowedMethods());
app.use(router.routes());
app.use(router.allowedMethods());
app.use(mount('/pi', provider));

// Keep loopback as the safe default. A private Tailscale bind is used only on
// the Oracle auth host so GCP can relay the existing public issuer over the
// tailnet without opening an internet-facing listener.
const localBind = process.env.OIDC_LOCAL_BIND || '127.0.0.1';
const localServer = app.listen(Number(process.env.OIDC_LOCAL_PORT || 18083), localBind);
const privateApp = new Koa();
privateApp.proxy = true;
privateApp.use(bodyParser({ enableTypes: ['form'], formLimit: '8kb' }));
privateApp.use(async (ctx, next) => {
  ctx.request.headers['x-forwarded-host'] = 'relay-gcp.bchbenjamin.in';
  ctx.request.headers['x-forwarded-proto'] = 'https';
  if (ctx.method !== 'POST' || ctx.path !== '/pi/token/introspection') { ctx.status = 404; ctx.body = 'Not found'; return; }
  await next();
});
privateApp.use(mount('/pi', provider));
const tailnetServer = privateApp.listen(Number(process.env.OIDC_PRIVATE_PORT || 18084), process.env.OIDC_TAILNET_BIND || '100.86.220.83');
console.log(JSON.stringify({event:'hermes_oauth_started',issuer,resource,local_bind:localBind,local_port:18083,private_port:18084}));
async function shutdown() {
  await Promise.all([new Promise((resolve) => localServer.close(resolve)), new Promise((resolve) => tailnetServer.close(resolve)), ...(registryBroker?[new Promise(resolve=>registryBroker.close(resolve))]:[])]);
  await getPool(process.env.HERMES_AUTH_DATABASE_URL).end();
  process.exit(0);
}
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
