import {test} from 'node:test';
import assert from 'node:assert/strict';
import worker, {handle} from './worker.mjs';
const origin='https://coneale.bchbenjamin.in';
test('admin ingress calls the Oracle origin directly and preserves cookie isolation',async()=>{
 let called=0;
 const fake=async(url,opts)=>{called++;assert.equal(url,'https://coneale-origin.bchbenjamin.in/pi/auth/connections');assert.equal(opts.headers.get('cookie'),'__Host-hermes-grant-admin=fixture');assert.equal(opts.headers.get('authorization'),null);return new Response('ok',{headers:{'set-cookie':'__Host-hermes-grant-admin=fixture; Secure; HttpOnly; Path=/','cache-control':'public'}})};
 assert.equal((await handle(new Request(origin+'/'))).status,404);
 assert.equal((await handle(new Request(origin+'/pi/token/introspection'),fake)).status,404);
 assert.equal((await handle(new Request(origin+'/pi/mcp/mcp'),fake)).status,404);
 assert.equal((await handle(new Request(origin+'/pi/auth/connections',{method:'POST',headers:{origin:'https://attacker.example','content-type':'application/x-www-form-urlencoded'},body:'a=b'}),fake)).status,403);
 assert.equal(called,0);
 const res=await handle(new Request(origin+'/pi/auth/connections',{headers:{cookie:'other=private; __Host-hermes-grant-admin=fixture',authorization:'Bearer other'}}),fake);
 assert.equal(res.status,200);assert.equal(res.headers.get('cache-control'),'no-store');assert.match(res.headers.get('set-cookie'),/__Host-hermes-grant-admin/);
});

test('admin ingress rewrites only expected Oracle or canonical OAuth redirects',async()=>{
 const fromOracle=await handle(new Request(origin+'/pi/auth/connections'),async()=>new Response(null,{status:302,headers:{location:'https://coneale-origin.bchbenjamin.in/pi/auth/sessions'}}));
 assert.equal(fromOracle.status,302);assert.equal(fromOracle.headers.get('location'),'/pi/auth/sessions');
 const canonical=await handle(new Request(origin+'/pi/auth/sessions/login',{method:'POST',headers:{origin, 'content-type':'application/x-www-form-urlencoded'},body:'fixture=1'}),async()=>new Response(null,{status:303,headers:{location:'https://relay-gcp.bchbenjamin.in/pi/auth/connections'}}));
 assert.equal(canonical.status,303);assert.equal(canonical.headers.get('location'),'/pi/auth/connections');
 const hostile=await handle(new Request(origin+'/pi/auth/connections'),async()=>new Response(null,{status:302,headers:{location:'https://attacker.example/pi/auth/sessions'}}));
 assert.equal(hostile.status,502);
});

test('OAuth callback is narrow and sends no browser credentials',async()=>{
 const p='/pi/auth/connections/callback/coneale-admin-demo';
 const fake=async(url,opt)=>{
   assert.equal(url,'https://coneale-origin.bchbenjamin.in'+p+'?code=fixture&state=nonce');
   assert.equal(opt.headers.cookie,undefined);
   return new Response('ok');
 };
 const r=await handle(new Request(origin+p+'?code=fixture&state=nonce',{headers:{cookie:'private=1'}}),fake);
 assert.equal(r.status,200);
 for(const q of ['?code=x','?code=x&state=y&state=z','?code=x&state=y&error=bad','?code=x&state=y&url=https://evil.example']){
  assert.equal((await handle(new Request(origin+p+q),()=>{throw Error('unexpected')})).status,400);
 }
});

test('provider authorization redirect is accepted only for the exact owner create action',async()=>{
 const fake=async()=>new Response(null,{status:303,headers:{location:'https://provider.example/authorize?state=fixture','X-Coneale-Provider-Authorization':'1'}});
 const post=op=>new Request(origin+'/pi/auth/connections',{method:'POST',headers:{origin,'content-type':'application/x-www-form-urlencoded'},body:'operation='+op});
 const allowed=await handle(post('native-create'),fake);
 assert.equal(allowed.status,303);assert.equal(allowed.headers.get('location'),'https://provider.example/authorize?state=fixture');
 assert.equal((await handle(post('native-remove'),fake)).status,502);
 assert.equal((await handle(post('native-create'),async()=>new Response(null,{status:303,headers:{location:'https://provider.example/authorize'}}))).status,502);
 assert.equal((await handle(new Request(origin+'/pi/auth/connections'),fake)).status,502);
});

test('admin ingress allows redesigned console sections',async()=>{
 const fake=async(url)=>new Response('ok:'+new URL(url).pathname+new URL(url).search,{status:200});
 for(const path of ['/pi/auth/overview','/pi/auth/nodes','/pi/auth/cloud','/pi/auth/tasks','/pi/auth/workflows','/pi/auth/skills','/pi/auth/browser','/pi/auth/gateway','/pi/auth/settings']){
  const res=await handle(new Request(origin+path,{headers:{cookie:'__Host-hermes-grant-admin=fixture'}}),fake);
  assert.equal(res.status,200);
  assert.equal(await res.text(),'ok:'+path);
 }
 const taskDetail=await handle(new Request(origin+'/pi/auth/tasks?task_id=task_0123456789abcdef01234567',{headers:{cookie:'__Host-hermes-grant-admin=fixture'}}),fake);
 assert.equal(taskDetail.status,200);
 assert.equal(await taskDetail.text(),'ok:/pi/auth/tasks?task_id=task_0123456789abcdef01234567');
});


test('public root and static assets are served independently from private admin routes',async()=>{
 const seen=[];
 const assets={fetch:async request=>{const path=new URL(request.url).pathname;seen.push(path);return new Response('asset:'+path,{status:200,headers:{'content-type':path.endsWith('.css')?'text/css':'text/html'}});}};
 for(const path of ['/','/showcase.css','/showcase.js','/favicon.svg']){
  const response=await worker.fetch(new Request(origin+path),{ASSETS:assets});
  assert.equal(response.status,200);
  assert.equal(await response.text(),'asset:'+path);
 }
 assert.deepEqual(seen,['/','/showcase.css','/showcase.js','/favicon.svg']);
});

test('owner approvals login and logout actions pass through the private ingress',async()=>{
 for(const path of ['/pi/auth/approvals/login','/pi/auth/approvals/logout']){
  const request=new Request(origin+path,{method:'POST',headers:{origin,'content-type':'application/x-www-form-urlencoded'},body:'csrf=fixture'});
  const response=await handle(request,async()=>new Response(null,{status:303,headers:{location:'https://coneale-origin.bchbenjamin.in/pi/auth/approvals'}}));
  assert.equal(response.status,303);
  assert.equal(response.headers.get('location'),'/pi/auth/approvals');
 }
});

test('legacy owner-console entry URLs redirect to the canonical private sign-in page',async()=>{
 const assets={fetch:async()=>new Response('public asset',{status:200})};
 for(const path of ['/pi/auth','/pi/auth/','/pi/auth/login']){
  const response=await worker.fetch(new Request(origin+path),{ASSETS:assets});
  assert.equal(response.status,303);
  assert.equal(response.headers.get('location'),'https://ai.bchbenjamin.in'+path);
  assert.equal(response.headers.get('cache-control'),'no-store');
 }
 const post=await worker.fetch(new Request(origin+'/pi/auth/login',{method:'POST'}),{ASSETS:assets});
 assert.equal(post.status,410);
});
