import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { generateKeyPairSync, randomBytes, scryptSync, createHash } from 'node:crypto';
import { createServer } from 'node:net';
import { createServer as createHttpServer } from 'node:http';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { exactRedirectAllowed, supportedClientIdDocument, supportedChatGptCimdClient } from '../src/policy.js';

let child;
let base;
let temp;
let output = '';
let testPassword;
let privateBase;
let testIntrospectionId;
let testIntrospectionSecret;
const portfolioAdminSecret=randomBytes(32).toString("base64url"),portfolioAgentSecret=randomBytes(32).toString("base64url"),portfolioIntrospectionSecret=randomBytes(32).toString("base64url");
const portfolioResource="https://admin.bchbenjamin.in/mcp",portfolioCallback="https://admin.bchbenjamin.in/oauth/callback",agentCallback="http://127.0.0.1:53682/callback";
let approvalApi;
const gatewayServiceToken='g'.repeat(32);let gatewayCalls=0;
let invalidateApi;
let invalidateCalls=0;
let invalidateFailRemaining=0;
const approvalExpiry=new Date(Date.now()+15*60*1000).toISOString();
const approvalTask={task_id:'task_'+'1'.repeat(24),target_node:'pi5',operation:'exec',client_id:'oauth-fixture',user_identity:'owner-fixture',required_scope:'terminal:execute',approval_reason:'Run the requested task.',approval_consequences:'Executes the exact argv on pi5.',created_at:new Date().toISOString(),approval_expires_at:approvalExpiry,status:'approval_required',requires_approval:true,approved:false,approval_level:'routine',payload:{argv:['echo','<script>fixture</script>']}};
const criticalTask={...approvalTask,task_id:'task_'+'2'.repeat(24),approval_level:'critical',payload:{argv:['rm','fixture']}};
const criticalSecond={...criticalTask,task_id:'task_'+'3'.repeat(24)};
const criticalThird={...criticalTask,task_id:'task_'+'4'.repeat(24)};
let fixtureTasks=[approvalTask,criticalTask,criticalSecond,criticalThird];
let decisions=[];

async function freePort() {
  const server = createServer();
  await new Promise((resolve, reject) => server.listen(0, '127.0.0.1', resolve).once('error', reject));
  const { port } = server.address();
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  return port;
}

async function waitFor(url) {
  const end = Date.now() + 10000;
  while (Date.now() < end) {
    if (child.exitCode !== null) throw new Error(`Auth server exited during startup: ${output.slice(-2000)}`);
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(250) });
      if (response.ok) return;
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Auth server did not start: ${output.slice(-2000)}`);
}

before(async () => {
  temp = await mkdtemp(join(tmpdir(), 'hermes-oauth-test-'));
  const localPort = await freePort();
  const privatePort = await freePort();
  privateBase = `http://127.0.0.1:${privatePort}`;
  const { privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const jwk = privateKey.export({ format: 'jwk' });
  Object.assign(jwk, { kid: 'test-signing-key', use: 'sig', alg: 'RS256' });
  const jwksPath = join(temp, 'jwks.json');
  await writeFile(jwksPath, JSON.stringify({ keys: [jwk] }), { mode: 0o600 });
  const issuer = 'https://relay-gcp.bchbenjamin.in/pi';
  base = `http://127.0.0.1:${localPort}`;
  const passwordSalt = randomBytes(16);
  testPassword = randomBytes(32).toString('base64url');
  const passwordHash = `${passwordSalt.toString('hex')}:${scryptSync(testPassword, passwordSalt, 64, { N: 16384, r: 8, p: 1, maxmem: 64 * 1024 * 1024 }).toString('hex')}`;
  approvalApi=createHttpServer((req,res)=>{
    res.setHeader('content-type','application/json');
    if(req.url.startsWith('/management/')){
      if(req.headers.authorization!=='Bearer '+gatewayServiceToken){res.statusCode=401;res.end('{}');return;}
      gatewayCalls++;
      if(req.method==='POST'&&req.url==='/management/keys'){res.statusCode=201;res.end(JSON.stringify({id:'issued-fixture',value:'one-time-fixture-value'}));return;}
      if(req.url==='/management/providers'){res.end(JSON.stringify([{name:'Acceptance fixture',type:'openai',models:['fixture-model'],managed:true,enabled:false}]));return;}
      res.end(JSON.stringify([]));return;
    }
    if(req.headers.authorization!=='Bearer approval-test-only'){res.statusCode=403;res.end('{}');return;}
    if(req.method==='GET'&&req.url==='/v1/tasks/owner-overview'){
      res.end(JSON.stringify({workers:[{node_id:'pi-fixture',status:'online',last_seen:'recent'}],pending:2,operations:[]}));return;
    }
    if(req.method==='GET'&&req.url==='/v1/tasks/pending-approval?limit=200'){res.end(JSON.stringify({tasks:fixtureTasks}));return;}
    if(req.method==='POST'){
      const task=fixtureTasks.find(t=>req.url==='/v1/tasks/'+t.task_id+'/approve'||req.url==='/v1/tasks/'+t.task_id+'/cancel');
      if(task){const approved=req.url.endsWith('/approve');decisions.push(req.url);fixtureTasks=fixtureTasks.filter(t=>t!==task);res.end(JSON.stringify({task_id:task.task_id,status:approved?'queued':'cancelled',approved}));return;}
    }
    res.statusCode=409;res.end('{}');
  });
  await new Promise(resolve=>approvalApi.listen(0,'127.0.0.1',resolve));
  const approvalTokenPath=join(temp,'approval-token');
  await writeFile(approvalTokenPath,'approval-test-only',{mode:0o600});
  const testIntrospectionIdVal = 'pai-resource-server-test';
  const testIntrospectionSecretVal = randomBytes(32).toString('base64url');
  const expectedBasic = 'Basic ' + Buffer.from(testIntrospectionIdVal + ':' + testIntrospectionSecretVal).toString('base64');
  invalidateApi=createHttpServer((req,res)=>{
    invalidateCalls+=1;
    if(req.headers.authorization!==expectedBasic){res.statusCode=403;res.end('{}');return;}
    if(invalidateFailRemaining>0){invalidateFailRemaining-=1;res.statusCode=503;res.end('{}');return;}
    res.statusCode=200;res.end('{"cleared":true}');
  });
  await new Promise(resolve=>invalidateApi.listen(0,'127.0.0.1',resolve));
  const gatewayTokenPath=join(temp,'gateway-token');await writeFile(gatewayTokenPath,gatewayServiceToken,{mode:0o600});
  const env = {
    ...process.env,
    PAI_APPROVAL_TOKEN_FILE:approvalTokenPath,
    CONEALE_GATEWAY_MANAGEMENT_TOKEN_FILE:gatewayTokenPath,
    CONEALE_TEST_GATEWAY_BASE:'http://127.0.0.1:'+approvalApi.address().port,
    PAI_TEST_APPROVAL_API_BASE:'http://127.0.0.1:'+approvalApi.address().port,
    PAI_TEST_INVALIDATE_URL:'http://127.0.0.1:'+invalidateApi.address().port,
    PAI_APPROVAL_TELEGRAM_BOT_TOKEN:'',
    PAI_APPROVAL_TELEGRAM_OWNER_CHAT:'',
    NODE_ENV: 'test',
    PORTFOLIO_AUTH_ENABLED:'1',PORTFOLIO_ADMIN_CLIENT_SECRET:portfolioAdminSecret,PORTFOLIO_AGENT_CLIENT_SECRET:portfolioAgentSecret,PORTFOLIO_INTROSPECTION_SECRET:portfolioIntrospectionSecret,
    OIDC_ISSUER: issuer,
    OIDC_RESOURCE: 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
    OIDC_COOKIE_KEY: randomBytes(48).toString('base64url'),
    OIDC_JWKS_FILE: jwksPath,
    OIDC_LOCAL_PORT: String(localPort),
    OIDC_LOCAL_BIND: '127.0.0.1',
    OIDC_PRIVATE_PORT: String(privatePort),
    OIDC_TAILNET_BIND: '127.0.0.1',
    PAI_OAUTH_INTROSPECTION_ID: testIntrospectionIdVal,
    PAI_OAUTH_INTROSPECTION_SECRET: testIntrospectionSecretVal,
    HERMES_AUTH_DATABASE_URL: 'postgres://test:test@127.0.0.1:1/test',
    HERMES_OWNER_USER_ID: 'owner-fixture',
    HERMES_OWNER_EMAIL: 'owner@example.test',
    HERMES_PASSWORD_HASH: passwordHash,
    HERMES_TOTP_SECRET: 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ',
  };
  testIntrospectionId = env.PAI_OAUTH_INTROSPECTION_ID;
  testIntrospectionSecret = env.PAI_OAUTH_INTROSPECTION_SECRET;
  child = spawn(process.execPath, ['src/server.js'], { cwd: new URL('..', import.meta.url), env, stdio: ['ignore','pipe','pipe'] });
  child.stdout.on('data', (chunk) => { output += chunk.toString(); });
  child.stderr.on('data', (chunk) => { output += chunk.toString(); });
  await waitFor(`${base}/health`);
});

after(async () => {
  if (child && child.exitCode === null) {
    child.kill('SIGTERM');
    await new Promise((resolve) => child.once('exit', resolve));
  }
  if(approvalApi) await new Promise(resolve=>approvalApi.close(resolve));
  if(invalidateApi) await new Promise(resolve=>invalidateApi.close(resolve));
  if (temp) await rm(temp, { recursive: true, force: true });
});

test('OAuth discovery publishes issuer, audience flow, PKCE, CIMD, and revocation', async () => {
  const forwardHeaders = { host: 'relay-gcp.bchbenjamin.in', 'x-forwarded-host': 'relay-gcp.bchbenjamin.in', 'x-forwarded-proto': 'https' };
  const metadataResponse = await fetch(`${base}/pi/.well-known/openid-configuration`, { headers: forwardHeaders });
  assert.equal(metadataResponse.status, 200, output.slice(-1500));
  const metadata = await metadataResponse.json();
  assert.equal(metadata.issuer, 'https://relay-gcp.bchbenjamin.in/pi');
  assert.ok(metadata.scopes_supported.includes('portfolio:admin'));
  assert.equal(metadata.authorization_endpoint, `${metadata.issuer}/auth`);
  assert.equal(metadata.token_endpoint, `${metadata.issuer}/token`);
  assert.equal(metadata.registration_endpoint, undefined);
  assert.equal(metadata.revocation_endpoint, `${metadata.issuer}/token/revocation`);
  assert.deepEqual(metadata.code_challenge_methods_supported, ['S256']);
  assert.deepEqual([...metadata.token_endpoint_auth_methods_supported].sort(), ['client_secret_basic','none','private_key_jwt']);
  assert.equal(metadata.authorization_response_iss_parameter_supported, true);
  assert.equal(metadata.client_id_metadata_document_supported, true);

  const asResponse = await fetch(`${base}/.well-known/oauth-authorization-server/pi`);
  assert.equal(asResponse.status, 200);
  assert.equal((await asResponse.json()).issuer, metadata.issuer);

  const protectedResponse = await fetch(`${base}/.well-known/oauth-protected-resource/pi/mcp/mcp`);
  assert.equal(protectedResponse.status, 200);
  const protectedMetadata = await protectedResponse.json();
  assert.equal(protectedMetadata.resource, 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp');
  assert.deepEqual(protectedMetadata.authorization_servers, [metadata.issuer]);
});

test('CIMD accepts only ChatGPT-hosted client documents', () => {
  assert.equal(supportedClientIdDocument('https://chatgpt.com/oauth/client.json'), true);
  assert.equal(supportedClientIdDocument('https://chatgpt.com/oauth/callback-123/client.json'), true);
  assert.equal(supportedClientIdDocument('https://evil.example/oauth/client.json'), false);
  assert.equal(supportedClientIdDocument('http://chatgpt.com/oauth/client.json'), false);
});

test('resource audience is required and private introspection rejects unauthenticated requests', async () => {
  const response = await fetch(`${base}/pi/token/introspection`, { method: 'POST', body: 'token=invalid', headers: { 'content-type':'application/x-www-form-urlencoded' } });
  assert.equal(response.status, 400, output.slice(-1500));
  const badResource = await fetch(`${base}/pi/auth?client_id=missing&response_type=code&redirect_uri=https%3A%2F%2Fchatgpt.com%2Fconnector_platform_oauth_redirect&scope=openid&state=x&code_challenge=abc&code_challenge_method=S256&resource=https%3A%2F%2Fevil.example`);
  assert.ok([400,401].includes(badResource.status));
});

test('redirect URI and CIMD client policy are exact and owner-safe', () => {
  assert.equal(exactRedirectAllowed('https://chatgpt.com/connector_platform_oauth_redirect'), true);
  assert.equal(exactRedirectAllowed('https://chatgpt.com.evil.invalid/connector_platform_oauth_redirect'), false);
  assert.equal(exactRedirectAllowed('https://chatgpt.com/connector_platform_oauth_redirect/evil'), false);
  assert.equal(supportedChatGptCimdClient({clientId:'https://chatgpt.com/oauth/client.json',redirectUris:['https://chatgpt.com/connector_platform_oauth_redirect'],tokenEndpointAuthMethod:'none'}), true);
  assert.equal(supportedChatGptCimdClient({clientId:'https://chatgpt.com/oauth/client.json',redirectUris:['https://chatgpt.com/connector_platform_oauth_redirect'],tokenEndpointAuthMethod:'private_key_jwt'}), true);
  assert.equal(supportedChatGptCimdClient({clientId:'https://chatgpt.com/oauth/client.json',redirectUris:['https://evil.invalid/callback'],tokenEndpointAuthMethod:'none'}), false);
});


test('authorization endpoint enforces exact redirect URIs and PKCE S256', async () => {
  const headers = { host: 'relay-gcp.bchbenjamin.in', 'x-forwarded-host': 'relay-gcp.bchbenjamin.in', 'x-forwarded-proto': 'https' };
  const baseParams = {
    client_id: 'oauth-test-client', response_type: 'code',
    redirect_uri: 'https://chatgpt.com/connector_platform_oauth_redirect',
    scope: 'openid nodes:read', state: 'test-state',
    resource: 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
  };
  const badRedirect = new URLSearchParams({ ...baseParams, redirect_uri: 'https://evil.invalid/callback', code_challenge: 'a'.repeat(43), code_challenge_method: 'S256' });
  const badRedirectResponse = await fetch(`${base}/pi/auth?${badRedirect}`, { headers, redirect: 'manual' });
  assert.equal(badRedirectResponse.status, 400);

  const missingPkce = new URLSearchParams(baseParams);
  const missingPkceResponse = await fetch(`${base}/pi/auth?${missingPkce}`, { headers, redirect: 'manual' });
  assert.equal(missingPkceResponse.status, 303);
  const missingPkceError = new URL(missingPkceResponse.headers.get('location'));
  assert.equal(missingPkceError.searchParams.get('error'), 'invalid_request');
  assert.equal(missingPkceError.searchParams.get('iss'), 'https://relay-gcp.bchbenjamin.in/pi');

  const plainPkce = new URLSearchParams({ ...baseParams, code_challenge: 'a'.repeat(43), code_challenge_method: 'plain' });
  const plainPkceResponse = await fetch(`${base}/pi/auth?${plainPkce}`, { headers, redirect: 'manual' });
  assert.equal(plainPkceResponse.status, 303);
  const plainPkceError = new URL(plainPkceResponse.headers.get('location'));
  assert.equal(plainPkceError.searchParams.get('error'), 'invalid_request');
  assert.equal(plainPkceError.searchParams.get('iss'), 'https://relay-gcp.bchbenjamin.in/pi');
});

test('authorization code exchange validates PKCE, rotates refresh tokens, and revokes access', async () => {
  const cookies = new Map();
  const forwarded = { host: 'relay-gcp.bchbenjamin.in', 'x-forwarded-host': 'relay-gcp.bchbenjamin.in', 'x-forwarded-proto': 'https' };
  const headers = () => ({ ...forwarded, ...(cookies.size ? { cookie: [...cookies].map(([k,v]) => `${k}=${v}`).join('; ') } : {}) });
  const call = async (url, data, origin='https://relay-gcp.bchbenjamin.in') => {
    const response = await fetch(url, {
      method: data ? 'POST' : 'GET',
      redirect: 'manual',
      headers: { ...headers(), ...(data ? { 'content-type':'application/x-www-form-urlencoded', origin } : {}) },
      ...(data ? { body: new URLSearchParams(data) } : {}),
    });
    for (const setCookie of response.headers.getSetCookie()) {
      const pair = setCookie.split(';', 1)[0];
      const index = pair.indexOf('=');
      if (index > 0) cookies.set(pair.slice(0,index), pair.slice(index+1));
    }
    return response;
  };
  const localizeIssuer = (url) => {
    const parsed=new URL(url);
    return parsed.hostname==='relay-gcp.bchbenjamin.in'
      ? new URL(`${parsed.pathname}${parsed.search}${parsed.hash}`,base)
      : parsed;
  };
  const begin = async (scope='openid offline_access nodes:read', deny=false, clientId='oauth-test-client', selected=scope.split(' '), persist=true, target='https://relay-gcp.bchbenjamin.in/pi/mcp/mcp') => {
    const trace=[];
    const verifier = randomBytes(48).toString('base64url');
    const challenge = createHash('sha256').update(verifier).digest('base64url');
    const redirectUri = clientId==='portfolio-admin'?portfolioCallback:clientId==='portfolio-agent'?agentCallback:'https://chatgpt.com/connector_platform_oauth_redirect';
    const params = new URLSearchParams({
      client_id:clientId, response_type:'code', redirect_uri:redirectUri,
      scope, state:randomBytes(12).toString('hex'),
      ...(scope.split(' ').includes('openid') ? {nonce:randomBytes(12).toString('hex')} : {}), prompt:'consent', resource:target,
      code_challenge:challenge, code_challenge_method:'S256',
    });
    let response = await call(`${base}/pi/auth?${params}`);
    assert.equal(response.status,303,output.slice(-1500));
    let next = localizeIssuer(new URL(response.headers.get('location'),`${base}/pi/auth`));
    const follow = async (start) => {
      let url=localizeIssuer(start);
      for (let i=0;i<8;i++) {
        if (url.href.startsWith(redirectUri+'?')) return { callback:url };
        const res=await call(url);
        trace.push(`${res.status}:${url.pathname.replace(/\/interaction\/[^/]+/,'/interaction/{uid}')}`);
        if (res.status===200) return { page:url, response:res };
        const errorBody=[302,303].includes(res.status)?'':(await res.clone().text()).slice(0,240);
        assert.ok([302,303].includes(res.status),`unexpected OAuth interaction HTTP ${res.status}; cookies=${[...cookies.keys()].join(',')}; path=${url.pathname}; body=${errorBody}`);
        url=localizeIssuer(new URL(res.headers.get('location'),url));
      }
      throw new Error('OAuth interaction redirect limit exceeded');
    };
    let step=await follow(next);
    if (step.response) {
      let page=step.page;
      let html=await step.response.clone().text();
      if (html.includes('Sign in to Coneale')) {
        const csrf=html.match(/name="csrf" value="([^"]+)"/)?.[1];
        assert.ok(csrf,'login form did not include a CSRF token');
        const uid=page.pathname.split('/').at(-1);
        response=await call(`${base}/pi/auth/interaction/${uid}/login`,{
          csrf,email:'owner@example.test',credential:testPassword,method:'password',
        });
        trace.push(`${response.status}:/interaction/login`);
        assert.ok([302,303].includes(response.status),`owner login HTTP ${response.status}: ${(await response.clone().text()).slice(0,180)}; server=${output.slice(-500)}`);
        step=await follow(localizeIssuer(new URL(response.headers.get('location'),`${base}/pi/auth`)));
      }
      if (step.response) {
        page=step.page;
        html=await step.response.clone().text();
        assert.ok(html.includes('Authorize access'),'owner consent form did not load');
        assert.ok(html.includes('#0075ff') && html.includes('width=device-width, initial-scale=1'));
        const formAction=clientId==='portfolio-admin'?portfolioCallback:clientId==='portfolio-agent'?agentCallback:'https://chatgpt.com';
        assert.ok(step.response.headers.get('content-security-policy')?.includes("form-action 'self' "+formAction+";"));
        assert.ok(html.includes('Allow access') && html.includes('/deny'));
        const csrf=html.match(/name="csrf" value="([^"]+)"/)?.[1];
        assert.ok(csrf,'consent form did not include a CSRF token');
        const uid=page.pathname.split('/').at(-1);
        const body={csrf,consent_version:'1',duration:'3600',...Object.fromEntries(selected.filter(s=>s!=='openid').map(s=>['allow:'+s,'yes']))};
        if (persist && !scope.split(' ').includes('offline_access')) body.implicit_refresh='yes';
        response=await call(`${base}/pi/auth/interaction/${uid}/${deny?"deny":"consent"}`,body);
        trace.push(`${response.status}:/interaction/consent`);
        assert.ok([302,303].includes(response.status),`consent HTTP ${response.status}: ${(await response.clone().text()).slice(0,180)}`);
        step=await follow(localizeIssuer(new URL(response.headers.get('location'),`${base}/pi/auth`)));
      }
    }
    const nextCallback=step.callback;
    const pageText=step.response?await step.response.clone().text():'';
    assert.ok(nextCallback,`authorization did not reach callback; trace=${trace.join(' -> ')}; response_path=${step.page?.pathname||'none'} status=${step.response?.status||'none'} title=${pageText.match(/<h1>([^<]+)/)?.[1]||'none'} server=${output.slice(-700)}`);
    assert.equal(nextCallback.searchParams.get('state'),params.get('state'));
    if (deny) {
      assert.equal(nextCallback.searchParams.get('error'),'access_denied',nextCallback.searchParams.get('error_description'));
      assert.equal(nextCallback.searchParams.get('code'),null);
      return;
    }
    assert.ok(nextCallback.searchParams.get('code'),'authorization code was not issued');
    assert.equal(nextCallback.searchParams.get('iss'),'https://relay-gcp.bchbenjamin.in/pi');
    return { code:nextCallback.searchParams.get('code'), verifier, redirectUri, clientId, target };
  };
  const exchange = async (authorization, verifier) => call(`${base}/pi/token`,{
    grant_type:'authorization_code', code:authorization.code, redirect_uri:authorization.redirectUri,
    client_id:authorization.clientId, code_verifier:verifier,
    resource:'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
  },'https://chatgpt.com');

  // Real authorization-code and consent flows for the two confidential clients.
  const portfolioExchange=async(a,secret)=>fetch(base+'/pi/token',{method:'POST',headers:{...forwarded,'content-type':'application/x-www-form-urlencoded',authorization:'Basic '+Buffer.from(a.clientId+':'+secret).toString('base64')},body:new URLSearchParams({grant_type:'authorization_code',code:a.code,redirect_uri:a.redirectUri,code_verifier:a.verifier,resource:a.target})});
  const inspectWith=async(token,id,secret)=>{const r=await fetch(privateBase+'/pi/token/introspection',{method:'POST',headers:{authorization:'Basic '+Buffer.from(id+':'+secret).toString('base64'),'content-type':'application/x-www-form-urlencoded'},body:new URLSearchParams({token})});assert.equal(r.status,200);return r.json()};
  const adminAuth=await begin('openid portfolio:admin',false,'portfolio-admin',['openid','portfolio:admin'],false,portfolioResource);
  const adminExchange=await portfolioExchange(adminAuth,portfolioAdminSecret);
  assert.equal(adminExchange.status,200,await adminExchange.clone().text());
  const adminTokens=await adminExchange.json();assert.ok(adminTokens.id_token);assert.ok(adminTokens.scope.includes('portfolio:admin'));assert.equal(adminTokens.refresh_token,undefined);
  assert.equal((await inspectWith(adminTokens.access_token,'portfolio-introspection',portfolioIntrospectionSecret)).active,false);
  const agentAuth=await begin('openid offline_access portfolio:read portfolio:edit portfolio:resume',false,'portfolio-agent',['openid','offline_access','portfolio:read','portfolio:resume'],false,portfolioResource);
  const agentExchange=await portfolioExchange(agentAuth,portfolioAgentSecret);
  assert.equal(agentExchange.status,200,await agentExchange.clone().text());
  const agentTokens=await agentExchange.json();assert.ok(agentTokens.refresh_token);
  const agentClaims=await inspectWith(agentTokens.access_token,'portfolio-introspection',portfolioIntrospectionSecret);
  assert.equal(agentClaims.active,true);assert.equal(agentClaims.aud,portfolioResource);assert.equal(agentClaims.client_id,'portfolio-agent');assert.ok(agentClaims.scope.includes('portfolio:resume'));assert.ok(!agentClaims.scope.includes('portfolio:edit'));
  assert.equal((await inspectWith(agentTokens.access_token,testIntrospectionId,testIntrospectionSecret)).active,false);
  // The real ChatGPT request contains all MCP scopes and no openid/offline_access.
  // It must leave consent on the first submission and return an actual code.
  const chatgptScopes='context:read context:write nodes:read files:read files:write terminal:execute services:manage deploy:execute sessions:read box:read box:execute beeper:read';
  await begin(chatgptScopes,true);
  const realRequest=await begin(chatgptScopes);
  const realExchange=await exchange(realRequest,realRequest.verifier);
  assert.equal(realExchange.status,200,await realExchange.clone().text());
  const realTokens=await realExchange.json();
  assert.deepEqual(new Set(realTokens.scope.split(' ')),new Set(chatgptScopes.split(' ')));
  assert.ok(realTokens.refresh_token, 'MCP-only scopes must receive a refresh token for the trusted test client');
  const mcpRefresh=await call(`${base}/pi/token`,{grant_type:'refresh_token',refresh_token:realTokens.refresh_token,client_id:'oauth-test-client',resource:'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp'},'https://chatgpt.com');
  assert.equal(mcpRefresh.status,200,await mcpRefresh.clone().text());
  const limitedAuth=await begin('nodes:read terminal:execute beeper:read',false,'oauth-test-client',['nodes:read'],false);
  const limitedResponse=await exchange(limitedAuth,limitedAuth.verifier);
  assert.equal(limitedResponse.status,200,await limitedResponse.clone().text());
  const limited=await limitedResponse.json();
  assert.equal(limited.scope,'nodes:read');
  assert.equal(limited.refresh_token,undefined);
  const limitedCheck=await fetch(`${privateBase}/pi/token/introspection`,{method:'POST',headers:{authorization:'Basic '+Buffer.from(testIntrospectionId+':'+testIntrospectionSecret).toString('base64'),'content-type':'application/x-www-form-urlencoded'},body:new URLSearchParams({token:limited.access_token})});
  assert.equal((await limitedCheck.json()).scope,'nodes:read');
  const authorization = await begin();
  const wrong = await exchange(authorization,randomBytes(48).toString('base64url'));
  assert.equal(wrong.status,400,'wrong PKCE verifier must be rejected');

  const validAuthorization = await begin();
  const tokenResponse = await exchange(validAuthorization,validAuthorization.verifier);
  assert.equal(tokenResponse.status,200,`${await tokenResponse.clone().text()}\n${output.slice(-1500)}`);
  const tokens = await tokenResponse.json();
  for (let i=0;i<20 && !output.includes('"event":"oauth_token_exchange","status":200');i++) await new Promise(resolve=>setTimeout(resolve,25));
  assert.ok(output.includes('"event":"oauth_browser_handoff","status":303,"callback":"stable","outcome":"code"'));
  assert.ok(output.includes('"event":"oauth_token_exchange","status":200'));
  assert.ok(!output.includes(tokens.access_token),'access token leaked into logs');

  assert.equal(tokens.token_type,'Bearer');
  assert.ok(tokens.expires_in > 0 && tokens.expires_in <= 3600);
  assert.ok(tokens.refresh_token,`refresh token absent; response keys=${Object.keys(tokens).join(',')}; scopes=${tokens.scope||''}; server=${output.slice(-1000)}`);
  const introspect = async (token) => {
    const auth=Buffer.from(`${testIntrospectionId}:${testIntrospectionSecret}`).toString('base64');
    return fetch(`${privateBase}/pi/token/introspection`,{
      method:'POST',headers:{authorization:`Basic ${auth}`,'content-type':'application/x-www-form-urlencoded'},
      body:new URLSearchParams({token}),
    });
  };
  const active=await introspect(tokens.access_token);
  assert.equal(active.status,200);
  const activeClaims=await active.json();
  assert.equal(activeClaims.active,true);
  assert.equal(activeClaims.iss,'https://relay-gcp.bchbenjamin.in/pi');
  assert.equal(activeClaims.aud,'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp');
  assert.ok(activeClaims.scope.includes('nodes:read'));

  const refreshResponse = await call(`${base}/pi/token`,{
    grant_type:'refresh_token', refresh_token:tokens.refresh_token,
    client_id:'oauth-test-client', resource:'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
  },'https://chatgpt.com');
  assert.equal(refreshResponse.status,200,output.slice(-1500));
  const rotated = await refreshResponse.json();
  assert.ok(rotated.refresh_token && rotated.refresh_token!==tokens.refresh_token);
  const replay = await call(`${base}/pi/token`,{
    grant_type:'refresh_token', refresh_token:tokens.refresh_token,
    client_id:'oauth-test-client', resource:'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
  },'https://chatgpt.com');
  assert.equal(replay.status,400,'refresh token replay must be rejected');

  const callsBeforeRevoke = invalidateCalls;
  const revoked = await call(`${base}/pi/token/revocation`,{
    token:rotated.access_token, token_type_hint:'access_token', client_id:'oauth-test-client',
  },'https://chatgpt.com');
  assert.equal(revoked.status,200,await revoked.clone().text());
  assert.ok(invalidateCalls >= callsBeforeRevoke + 1);
  const inactive=await introspect(rotated.access_token);
  assert.equal(inactive.status,200);
  assert.equal((await inactive.json()).active,false);

  // Cache invalidation recovers from transient 503s via retries and logs structured error if exhausted.
  const transientAuth = await begin();
  const transientTok = await (await exchange(transientAuth, transientAuth.verifier)).json();
  invalidateFailRemaining = 2;
  const callsBeforeTransient = invalidateCalls;
  assert.equal((await call(`${base}/pi/token/revocation`,{token:transientTok.access_token,token_type_hint:'access_token',client_id:'oauth-test-client'},'https://chatgpt.com')).status, 200);
  assert.ok(invalidateCalls >= callsBeforeTransient + 3);
  assert.ok(!output.includes('"event":"oauth_cache_invalidate_failed"'));

  const hardFailAuth = await begin();
  const hardFailTok = await (await exchange(hardFailAuth, hardFailAuth.verifier)).json();
  invalidateFailRemaining = 20;
  const callsBeforeHardFail = invalidateCalls;
  assert.equal((await call(`${base}/pi/token/revocation`,{token:hardFailTok.access_token,token_type_hint:'access_token',client_id:'oauth-test-client'},'https://chatgpt.com')).status, 200);
  invalidateFailRemaining = 0;
  assert.ok(invalidateCalls >= callsBeforeHardFail + 3);
  assert.ok(output.includes('"event":"oauth_cache_invalidate_failed"'));
});

test('owner session manager requires authenticated cookie and CSRF', async () => {
 const forwarded={host:'relay-gcp.bchbenjamin.in','x-forwarded-host':'relay-gcp.bchbenjamin.in','x-forwarded-proto':'https'};
 const cookies=new Map();
 const call=async(path,data,origin='https://relay-gcp.bchbenjamin.in')=>{
   const res=await fetch(base+path,{redirect:'manual',method:data?'POST':'GET',headers:{...forwarded,cookie:[...cookies].map(([k,v])=>k+'='+v).join('; '),...(data?{'content-type':'application/x-www-form-urlencoded',origin}:{})},...(data?{body:new URLSearchParams(data)}:{})});
   for(const line of res.headers.getSetCookie()){const pair=line.split(';')[0];const at=pair.indexOf('=');cookies.set(pair.slice(0,at),pair.slice(at+1));}
   return res;
 };
 const page=await call('/pi/auth/sessions');
 assert.equal(page.status,200);
 const html=await page.text();
 assert.match(html,/Sign in to Coneale/);
 assert.match(html,/\/pi\/auth\/sessions\/login/);
 const csrf=html.match(/name="csrf" value="([^"]+)"/)[1];
 assert.equal((await call('/pi/auth/sessions/change',{csrf,operation:'revoke',grant:'x'})).status,403);
 assert.equal((await call('/pi/auth/sessions/login',{csrf,method:'password',email:'owner@example.test',credential:testPassword},'https://evil.invalid')).status,403);
 const signedIn=await call('/pi/auth/sessions/login',{csrf,method:'password',email:'owner@example.test',credential:testPassword});
 assert.equal(signedIn.status,303);
 const manager=await call('/pi/auth/sessions');
 const managerHtml=await manager.text();
 assert.match(managerHtml,/Connected sessions/);
 const overview=await call('/pi/auth/connections');
 assert.equal(overview.status,200);
 const overviewHtml=await overview.text();
 if(process.env.CONEALE_CAPTURE_ADMIN_HTML)await writeFile(process.env.CONEALE_CAPTURE_ADMIN_HTML,overviewHtml,{mode:0o600});
 assert.match(overviewHtml,/<title>Integrations · Coneale<\/title>/);
 assert.doesNotMatch(overviewHtml,/Shared MCP|Native MCP ·|name="destination"|Approved read-only tool names/);
 assert.match(overviewHtml,/<title>Coneale administration<\/title>|Integrations/);
 assert.doesNotMatch(overviewHtml,/Shared MCP|Native MCP ·|Connect to/);
 assert.match(overviewHtml,/pi-fixture · online/);
 assert.match(overviewHtml,/Pending Telegram approvals<\/dt><dd>2<\/dd>/);
 assert.equal((await call('/pi/auth/sessions/change',{csrf:'forged',operation:'revoke',grant:'x'})).status,403);
 const current=managerHtml.match(/name="csrf" value="([^"]+)"/)[1];
 const beforeGateway=gatewayCalls;
 assert.equal((await call('/pi/auth/settings/gateway',{csrf:'forged',action:'keyCreate',name:'fixture'})).status,403);
 assert.equal(gatewayCalls,beforeGateway);
 assert.equal((await call('/pi/auth/settings/gateway',{csrf:current,action:'keyCreate',name:'fixture'},'https://evil.invalid')).status,403);
 assert.equal(gatewayCalls,beforeGateway);
 const keyPage=await call('/pi/auth/settings/gateway/keys');assert.equal(keyPage.status,200);
 const keyHtml=await keyPage.text();assert.match(keyHtml,/Inference API keys/);
 if(process.env.CONEALE_CAPTURE_GATEWAY_DIR){
  const providerHtml=await (await call('/pi/auth/settings/gateway/providers')).text();
  await writeFile(join(process.env.CONEALE_CAPTURE_GATEWAY_DIR,'providers.html'),providerHtml,{mode:0o600});
  await writeFile(join(process.env.CONEALE_CAPTURE_GATEWAY_DIR,'keys.html'),keyHtml,{mode:0o600});
 }

 const issue=await call('/pi/auth/settings/gateway',{csrf:current,action:'keyCreate',name:'fixture'});
 assert.equal(issue.status,200);assert.match(await issue.text(),/one-time-fixture-value/);
 assert.doesNotMatch(await (await call('/pi/auth/settings/gateway/keys')).text(),/one-time-fixture-value/);

 assert.equal((await call('/pi/auth/sessions/logout',{csrf:current})).status,303);
 assert.match(await (await call('/pi/auth/sessions')).text(),/Sign in to Coneale/);
});

test('legacy owner portal is read-only; owner decisions use Telegram buttons only',async()=>{
  const cookies=new Map();
  const forwarded={host:'relay-gcp.bchbenjamin.in','x-forwarded-host':'relay-gcp.bchbenjamin.in','x-forwarded-proto':'https'};
  const path='/pi/auth/approvals', query='?task='+approvalTask.task_id+'&intent=approve';
  const call=async(route,data,origin='https://relay-gcp.bchbenjamin.in')=>{
    const response=await fetch(base+route,{method:data?'POST':'GET',redirect:'manual',headers:{...forwarded,...(cookies.size?{cookie:[...cookies].map(([k,v])=>k+'='+v).join('; ')}:{}),...(data?{'content-type':'application/x-www-form-urlencoded',origin}:{})},...(data?{body:new URLSearchParams(data)}:{})});
    for(const c of response.headers.getSetCookie()){const pair=c.split(';',1)[0],i=pair.indexOf('=');if(i>0)cookies.set(pair.slice(0,i),pair.slice(i+1));}
    return response;
  };
  const csrfOf=html=>html.match(/name="csrf" value="([^"]+)"/)?.[1];
  let response=await call(path+query);
  assert.equal(response.status,200);
  let html=await response.text(),csrf=csrfOf(html);
  assert.ok(csrf&&html.includes('original Telegram message')&&!html.includes('fixture</script>'));
  assert.equal(response.headers.get('referrer-policy'),'strict-origin');
  assert.equal(decisions.length,0);
  response=await call(path+'/resolve',{task:approvalTask.task_id,intent:'approve',csrf,digest:'invalid'});
  assert.equal(response.status,410);
  assert.equal(decisions.length,0);
  response=await call(path+'/login',{task:approvalTask.task_id,intent:'approve',csrf,method:'password',email:'owner@example.test',credential:testPassword});
  assert.equal(response.status,303,await response.clone().text());
  response=await call(path+query);
  assert.equal(response.status,200);
  html=await response.text();csrf=csrfOf(html);
  assert.match(html,/This page is read-only/);
  assert.ok(html.includes('&lt;script&gt;fixture&lt;/script&gt;'));
  assert.doesNotMatch(html,/action="\/pi\/auth\/approvals\/resolve"|Approve this task|Deny this task/);
  assert.equal(decisions.length,0);
  const denied=await call(path+'/resolve',{task:approvalTask.task_id,intent:'approve',csrf,digest:'valid'});
  assert.equal(denied.status,410);
  assert.equal(decisions.length,0);
  assert.equal((await call(path+'/logout',{csrf})).status,303);
});


test('owner overview redirects anonymous requests to the session manager', async () => {
  const response=await fetch(base+'/pi/auth/overview',{redirect:'manual'});
  assert.equal(response.status,302);
  assert.equal(response.headers.get('location'),'/pi/auth/sessions');
});
