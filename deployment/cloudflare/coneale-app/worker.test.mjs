import test from 'node:test';
import assert from 'node:assert/strict';
import {handle} from './worker.mjs';
const app='https://ai.bchbenjamin.in';
test('main product root enters the existing authenticated console',async()=>{
 const r=await handle(new Request(app+'/'));
 assert.equal(r.status,303);assert.equal(r.headers.get('location'),'/pi/auth/overview');
 assert.equal((await handle(new Request('https://attacker.example/'))).status,404);
});
test('gateway remains gated before approved deployment',async()=>{
 assert.equal((await handle(new Request(app+'/codex/v1/models'))).status,503);
 assert.equal((await handle(new Request(app+'/codex/v1/models'),{GATEWAY_ENABLED:'true'})).status,503);
});
test('inference preserves path/auth/stream and excludes console cookies and native admin',async()=>{
 let calls=0;
 const response=await handle(new Request(app+'/codex/v1/responses',{method:'POST',headers:{authorization:'Bearer fixture',cookie:'private=1','x-coneale-inference-origin':'caller-header','content-type':'application/json'},body:'{"model":"ai-gateway"}'}),{GATEWAY_ENABLED:'true',INFERENCE_ORIGIN_KEY:'origin-fixture'},async req=>{
   calls++;assert.equal(req.url,'https://coneale-origin.bchbenjamin.in/gateway-api/codex/v1/responses');
   assert.equal(req.headers.get('authorization'),'Bearer fixture');
   assert.equal(req.headers.get('x-coneale-inference-origin'),'origin-fixture');assert.equal(req.headers.get('cookie'),null);
   assert.equal(req.cache,'no-store');
   assert.equal(await req.text(),'{"model":"ai-gateway"}');
   return new Response('data: fixture\n\n',{headers:{'content-type':'text/event-stream','set-cookie':'upstream=1'}});
 });
 assert.equal(response.status,200);assert.equal(await response.text(),'data: fixture\n\n');assert.equal(response.headers.get('set-cookie'),null);
 assert.equal(response.headers.get('cache-control'),'no-store');
 assert.equal((await handle(new Request(app+'/admin/provider-credentials'),{GATEWAY_ENABLED:'true'},()=>{throw Error('must not forward')})).status,404);
 assert.equal(calls,1);
});
test('owner settings use the new same-origin policy and existing CSRF cookies',async()=>{
 const r=await handle(new Request(app+'/pi/auth/settings/gateway',{headers:{cookie:'__Host-hermes-grant-admin=fixture; other=hidden'}}),{},async(url,opt)=>{
  assert.equal(url,'https://coneale-origin.bchbenjamin.in/pi/auth/settings/gateway');assert(!opt.headers.get('cookie').includes('other'));
  assert.equal(opt.cache,'no-store');
  return new Response('settings');
 });
 assert.equal(await r.text(),'settings');
});
test('canonical OAuth identifiers are preserved through the main host alias',async()=>{
 const r=await handle(new Request(app+'/pi/.well-known/openid-configuration'),{},async req=>{
  assert.equal(req.url,'https://coneale-origin.bchbenjamin.in/pi/.well-known/openid-configuration');
  assert.equal(req.cache,'no-store');
  return Response.json({issuer:'https://relay-gcp.bchbenjamin.in/pi'});
 });
 assert.equal((await r.json()).issuer,'https://relay-gcp.bchbenjamin.in/pi');
});
