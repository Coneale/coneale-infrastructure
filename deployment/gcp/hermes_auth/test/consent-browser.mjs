import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync, randomBytes, scryptSync } from 'node:crypto';
import { createServer } from 'node:net';
import { mkdtemp, writeFile, rm, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { consentBody, renderInteraction } from '../src/interaction-ui.js';
import { PUBLIC_SCOPES } from '../src/policy.js';

const require = createRequire(import.meta.url);
const { chromium } = require(
  process.env.CONEALE_PLAYWRIGHT
  || '/home/bchbenjamin/projects/siddhi/frontend/node_modules/playwright'
);

async function freePort() {
  const s = createServer();
  await new Promise((res, rej) => s.listen(0, '127.0.0.1', res).once('error', rej));
  const { port } = s.address();
  await new Promise((res, rej) => s.close((e) => (e ? rej(e) : res())));
  return port;
}

const requested = ['openid', ...PUBLIC_SCOPES];
const { html } = renderInteraction({
  title: 'Authorize access',
  subtitle: 'Stay in control.',
  clientId: 'https://chatgpt.com/oauth/client.json',
  csrf: 'csrf-browser-test',
  body: consentBody('browser-fixture', 'ChatGPT', requested, {
    clientId: 'https://chatgpt.com/oauth/client.json',
    implicitRefresh: true,
    defaultDuration: 7776000,
  }),
});

const browser = await chromium.launch({
  executablePath: process.env.CONEALE_CHROME || '/usr/bin/google-chrome',
  headless: true,
  args: ['--no-sandbox'],
});

let temp;
let child;
try {
  // 1. Real headless browser DOM, Select All, Deselect All, indeterminate, theme, and viewport checks.
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 844 } });
    await page.setContent(html);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, `overflow at width ${width}`);
    assert.equal(await page.locator('#duration').inputValue(), '7776000');
    const countLocator = page.locator('#consent-selection-count');
    assert.match(await countLocator.textContent(), /^0 of 15 optional selected · 1 required/);
    const master = page.locator('[data-consent-select-all]');
    assert.deepEqual(await master.evaluate((el) => ({ checked: el.checked, ind: el.indeterminate })), { checked: false, ind: false });

    await page.locator('input[name="allow:context:read"]').check();
    assert.match(await countLocator.textContent(), /^1 of 15 optional selected/);
    assert.deepEqual(await master.evaluate((el) => ({ checked: el.checked, ind: el.indeterminate })), { checked: false, ind: true });

    await page.locator('[data-consent-action="select-all"]').click();
    assert.match(await countLocator.textContent(), /^15 of 15 optional selected/);
    assert.deepEqual(await master.evaluate((el) => ({ checked: el.checked, ind: el.indeterminate })), { checked: true, ind: false });

    const allCheckedData = await page.locator('form[data-consent-form]').evaluate((f) => [...new FormData(f).keys()]);
    for (const s of PUBLIC_SCOPES) {
      assert.ok(allCheckedData.includes(`allow:${s}`), `Select all missed ${s}`);
    }
    assert.ok(!allCheckedData.includes('allow:nodes:admin'));
    assert.ok(!allCheckedData.includes('allow:tasks:approve'));

    await page.locator('[data-consent-action="deselect-all"]').click();
    assert.match(await countLocator.textContent(), /^0 of 15 optional selected/);
    assert.deepEqual(await master.evaluate((el) => ({ checked: el.checked, ind: el.indeterminate })), { checked: false, ind: false });

    // Select a partial subset and toggle dark -> light theme explicitly
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.reload().catch(() => {});
    await page.setContent(html);
    await page.locator('input[name="allow:context:read"]').check();
    await page.locator('input[name="allow:context:write"]').check();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark');
    await page.locator('[data-theme-toggle]').click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    if (width === 1280) {
      await mkdir('browser-evidence', { recursive: true });
      await page.screenshot({ path: 'browser-evidence/consent-light-desktop.png', fullPage: true });
    }
    await page.close();
  }

  // 2. Live OAuth consent submission via browser form data against test server.js + token introspection.
  temp = await mkdtemp(join(tmpdir(), 'coneale-consent-e2e-'));
  const localPort = await freePort();
  const privatePort = await freePort();
  const { privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const jwk = privateKey.export({ format: 'jwk' });
  Object.assign(jwk, { kid: 'consent-browser-k', use: 'sig', alg: 'RS256' });
  const jwksPath = join(temp, 'jwks.json');
  await writeFile(jwksPath, JSON.stringify({ keys: [jwk] }), { mode: 0o600 });
  const passwordSalt = randomBytes(16);
  const testPassword = randomBytes(24).toString('base64url');
  const passwordHash = `${passwordSalt.toString('hex')}:${scryptSync(testPassword, passwordSalt, 64, { N: 16384, r: 8, p: 1, maxmem: 64 * 1024 * 1024 }).toString('hex')}`;
  const introspectSecret = randomBytes(24).toString('base64url');
  let output = '';
  child = spawn(process.execPath, ['src/server.js'], {
    cwd: new URL('..', import.meta.url),
    env: {
      ...process.env,
      NODE_ENV: 'test',
      OIDC_ISSUER: 'https://relay-gcp.bchbenjamin.in/pi',
      OIDC_RESOURCE: 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
      OIDC_COOKIE_KEY: randomBytes(48).toString('base64url'),
      OIDC_JWKS_FILE: jwksPath,
      OIDC_LOCAL_PORT: String(localPort),
      OIDC_LOCAL_BIND: '127.0.0.1',
      OIDC_PRIVATE_PORT: String(privatePort),
      OIDC_TAILNET_BIND: '127.0.0.1',
      PAI_OAUTH_INTROSPECTION_ID: 'pai-browser-test',
      PAI_OAUTH_INTROSPECTION_SECRET: introspectSecret,
      HERMES_AUTH_DATABASE_URL: 'postgresql://unused:unused@127.0.0.1:5432/unused',
      HERMES_OWNER_USER_ID: 'hermes-owner',
      HERMES_OWNER_EMAIL: 'owner@example.test',
      HERMES_PASSWORD_HASH: passwordHash,
      HERMES_TOTP_SECRET: 'JBSWY3DPEHPK3PXP',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.on('data', (d) => (output += d.toString()));
  child.stderr.on('data', (d) => (output += d.toString()));
  const base = `http://127.0.0.1:${localPort}`;
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${base}/health`, { signal: AbortSignal.timeout(250) });
      if (r.ok) break;
    } catch {}
    await new Promise((r) => setTimeout(r, 100));
  }

  // Drive Chromium using route interception on https://relay-gcp.bchbenjamin.in -> 127.0.0.1:localPort
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const jar = new Map();
  const page = await context.newPage();
  const verifier = randomBytes(32).toString('base64url');
  const challenge = createHash('sha256').update(verifier).digest('base64url');
  const redirectUri = 'https://chatgpt.com/connector_platform_oauth_redirect';
  const authUrl = `${base}/pi/auth?` + new URLSearchParams({
    client_id: 'oauth-test-client',
    redirect_uri: redirectUri,
    response_type: 'code',
    scope: 'openid context:read context:write nodes:read',
    state: 'browser-e2e-state',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    resource: 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
  });

  // Helper to fetch locally while forwarding cookies so host-header/forwarded-proto work seamlessly
  const hdrs = { 'x-forwarded-host': 'relay-gcp.bchbenjamin.in', 'x-forwarded-proto': 'https' };
  const fetchLocal = async (u, init = {}) => {
    const url = u.replace('https://relay-gcp.bchbenjamin.in', base);
    const cookieHeader = [...jar.entries()].map(([k, v]) => `${k}=${v}`).join('; ');
    const r = await fetch(url, {
      ...init,
      redirect: 'manual',
      headers: { ...hdrs, ...(cookieHeader ? { cookie: cookieHeader } : {}), ...(init.headers || {}) },
    });
    for (const sc of r.headers.getSetCookie?.() || []) {
      const [nv] = sc.split(';');
      const eq = nv.indexOf('=');
      if (eq > 0) jar.set(nv.slice(0, eq), nv.slice(eq + 1));
    }
    return r;
  };

  let cur = await fetchLocal(authUrl);
  while ([302, 303].includes(cur.status)) {
    const loc = new URL(cur.headers.get('location'), base).href;
    cur = await fetchLocal(loc);
  }
  const loginHtml = await cur.text();
  const loginCsrf = loginHtml.match(/name="csrf" value="([^"]+)"/)?.[1];
  const loginUid = cur.url.replace(base, '').split('/').at(-1);
  cur = await fetchLocal(`${base}/pi/auth/interaction/${loginUid}/login`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ csrf: loginCsrf, method: 'password', email: 'owner@example.test', credential: testPassword }),
  });
  while ([302, 303].includes(cur.status)) {
    const loc = new URL(cur.headers.get('location'), base).href;
    cur = await fetchLocal(loc);
  }
  const consentHtml = await cur.text();
  const consentActionPath = consentHtml.match(/action="(\/pi\/auth\/interaction\/[^"]+\/consent)"/)?.[1];
  assert.ok(consentActionPath, 'consent form action missing');

  // Render exact server-returned consent HTML in real Chromium, use Select All + uncheck nodes:read, and read actual FormData!
  await page.setContent(consentHtml);
  await page.locator('[data-consent-action="select-all"]').click();
  await page.locator('input[name="allow:nodes:read"]').uncheck();
  assert.match(await page.locator('#consent-selection-count').textContent(), /^2 of 3 optional selected/);
  const formPairs = await page.locator('form[data-consent-form]').evaluate((f) => [...new FormData(f).entries()]);
  assert.equal(formPairs.find(([k]) => k === 'duration')?.[1], '7776000');
  const submitted = await fetchLocal(`${base}${consentActionPath}`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams(formPairs),
  });
  assert.ok([302, 303].includes(submitted.status));
  let cbResp = submitted;
  let callbackUrl;
  for (let i = 0; i < 6; i++) {
    const loc = cbResp.headers.get('location');
    if (loc && loc.startsWith(redirectUri)) {
      callbackUrl = new URL(loc);
      break;
    }
    cbResp = await fetchLocal(new URL(loc, base).href);
  }
  assert.ok(callbackUrl, `did not reach OAuth callback; server log: ${output.slice(-500)}`);
  const code = callbackUrl.searchParams.get('code');
  assert.ok(code, 'missing auth code');

  const tokRes = await fetch(`${base}/pi/token`, {
    method: 'POST',
    headers: { ...hdrs, 'content-type': 'application/x-www-form-urlencoded', origin: 'https://chatgpt.com' },
    body: new URLSearchParams({
      grant_type: 'authorization_code',
      code,
      redirect_uri: redirectUri,
      client_id: 'oauth-test-client',
      code_verifier: verifier,
      resource: 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp',
    }),
  });
  assert.equal(tokRes.status, 200);
  const tokJson = await tokRes.json();
  const introRes = await fetch(`http://127.0.0.1:${privatePort}/pi/token/introspection`, {
    method: 'POST',
    headers: {
      authorization: 'Basic ' + Buffer.from(`pai-browser-test:${introspectSecret}`).toString('base64'),
      'content-type': 'application/x-www-form-urlencoded',
    },
    body: new URLSearchParams({ token: tokJson.access_token }),
  });
  assert.equal(introRes.status, 200);
  const intro = await introRes.json();
  assert.equal(intro.active, true);
  assert.deepEqual(intro.scope.split(' ').sort(), ['context:read', 'context:write']);
  console.log('Browser consent E2E verified (390px, 1280px, Select All, Deselect All, partial selection, live token introspection):', intro.scope);
} finally {
  if (child) child.kill('SIGTERM');
  if (temp) await rm(temp, { recursive: true, force: true });
  await browser.close();
}
