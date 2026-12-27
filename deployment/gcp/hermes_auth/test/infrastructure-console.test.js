import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const server = await readFile(new URL('../src/server.js', import.meta.url), 'utf8');
const ui = await readFile(new URL('../src/interaction-ui.js', import.meta.url), 'utf8');
const cloudApi = await readFile(new URL('../../../../personal-ai-api/routes/cloud.py', import.meta.url), 'utf8');

test('Cloud page is reserved for OCI and GCP infrastructure providers', () => {
  assert.match(server, /filter\(p=>\['oci','gcp'\]\.includes\(p\.provider\)\)/);
  assert.match(server, /filter\(c=>\['oci','gcp'\]\.includes\(c\.provider\)\)/);
  assert.match(server, /filter\(r=>\['oci','gcp'\]\.includes\(r\.provider\)\)/);
  assert.match(server, /title:'Cloud & infrastructure'/);
  assert.match(server, /const coverageSection=/);
  assert.match(server, /name:'Oracle control-plane VM'/);
  assert.match(server, /name:'AWARESPAN training VM'/);
  assert.match(server, /name:'Google Cloud compute'/);
  assert.match(server, /\+coverageSection/);
});

test('developer and platform providers are rendered under Integrations with actionable controls', () => {
  assert.match(server, /filter\(p=>!\['oci','gcp'\]\.includes\(p\.provider\)\)/);
  assert.match(server, /id="cloud-integrations"/);
  assert.match(server, /Authenticate \/ configure/);
  assert.match(server, /Test &amp; sync/);
  assert.match(server, /name="action" value="revoke"/);
  assert.match(server, /name="credential_path"/);
  assert.match(server, /name="return_to" value="connections"/);
});

test('provider configure action sends account metadata and protected credential path to the Oracle API', () => {
  assert.match(server, /account_id:String\(ctx\.request\.body\?\.account_id/);
  assert.match(server, /account_name:String\(ctx\.request\.body\?\.account_name/);
  assert.match(server, /credential_path:String\(ctx\.request\.body\?\.credential_path/);
  assert.match(server, /\/v1\/cloud\/providers\/'\+encodeURIComponent\(provider\)\+'\/connect/);
});

test('node metrics are exposed only through an authenticated same-origin owner route', () => {
  assert.match(server, /router\.get\('\/auth\/cloud\/node-metrics'/);
  assert.match(server, /if\(!adminActive\(ctx\)\)\{ctx\.status=401;return;\}/);
  assert.match(server, /windowKey/);
  assert.match(server, /\/v1\/nodes\/'\+encodeURIComponent\(node\)\+'\/metrics/);
  assert.match(ui, /connect-src 'self'/);
  assert.match(cloudApi, /parent != central_dir/);
  assert.match(cloudApi, /credential\.is_symlink\(\)/);
  assert.match(cloudApi, /protected Oracle cloud directory/);
});

test('node health charts poll live heartbeat metrics and support multiple time windows', () => {
  assert.match(server, /data-node-health/);
  assert.match(server, /data-node-window/);
  assert.match(ui, /fetch\(url,\{credentials:'same-origin',cache:'no-store'/);
  assert.match(ui, /window\.setInterval\(refreshAll,15000\)/);
  assert.match(ui, /cpu_percent/);
  assert.match(ui, /memory_used_percent/);
  assert.match(ui, /storage_used_percent/);
  assert.match(server, /value="6h"/);
  assert.match(server, /value="24h"/);
  assert.match(server, /value="7d"/);
});

test('missing node telemetry has an explicit empty state instead of fabricated data', () => {
  assert.match(server, /Telemetry not reporting yet/);
  assert.match(server, /missing telemetry is never filled with estimates/);
  assert.match(ui, /No telemetry samples received/);
});

test('CLI integrations report Oracle host authentication rather than exposing credential forms', () => {
  assert.match(server, /paiApi\('\/v1\/cloud\/cli-status\?run_auth_check=true'\)/);
  assert.match(server, /control_plane_clis/);
  assert.match(server, /cliForProvider=\{neon:'neonctl',turso:'turso',cloudflare:'wrangler'/);
  assert.match(server, /Sign in on Oracle through your authorized SSH session/);
});

test('InstaBox account OAuth, hosted MCP credential, and worker enrollment are separate', () => {
  assert.match(server, /InstaBox account &amp; execution node/);
  assert.match(server, /settings\/oauth-apps/);
  assert.match(server, /machines:read machines:write/);
  assert.match(server, /hosted MCP endpoint/);
  assert.match(server, /existing <span class="mono">instabox<\/span> execution worker is offline/);
});

test('execution node removal is owner-confirmed, registration-only, and protects primary/control-plane nodes', () => {
  assert.match(server, /name="action" value="remove">Remove execution node/);
  assert.match(server, /action==='remove'/);
  assert.match(server, /paiApi\('\/v1\/nodes\/'\+encodeURIComponent\(nodeId\),'DELETE'\)/);
  assert.match(server, /This does not shut down or erase the machine/);
  assert.match(server, /tier==='primary_worker'/);
  assert.match(server, /'pi5'/);
});

test('Gateway edit forms are withheld unless a matching management backend responds successfully', async () => {
  const gatewayUi = await readFile(new URL('../src/gateway-settings.js', import.meta.url), 'utf8');
  assert.match(gatewayUi, /if\(result\?\.ok\)/);
  assert.match(gatewayUi, /Live Inference administration is not connected/);
  assert.match(gatewayUi, /Python service on/);
  assert.match(gatewayUi, /GoModel management listener/);
});
