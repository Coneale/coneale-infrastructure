import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,readFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {randomBytes} from 'node:crypto';
import {endpoint,publicIPv4,discover} from '../src/mcp-upstream.js';
import {Registry,broker,selection} from '../src/mcp-registry.js';
const schema={type:'object',properties:{query:{type:'string'}}};
const form={name:'docs',url:'https://docs.example.com/mcp',token:'fixture-upstream-secret',client:'oauth-fixture',tools:'search'};
function fixture(){
 let tools=[{name:'search',description:'Search',inputSchema:schema,annotations:{readOnlyHint:true}},{name:'delete',annotations:{readOnlyHint:false}}],calls=0;
 return {get calls(){return calls},set tools(v){tools=v},transport:async(_u,_t,fn)=>fn(async(method,args)=>{if(method==='tools/list')return {tools};if(method==='tools/call'){calls++;return {content:[{type:'text',text:'fixture result'}]};}throw Error('Unexpected method');})};
}
test('HTTPS and public IPv4 policy denies private, ambiguous or alternate origins',()=>{
 for(const u of ['http://example.com/mcp','https://127.0.0.1/mcp','https://[::1]/mcp','https://metadata.google.internal/mcp','https://a.example.com:1234/mcp','https://user:pw@a.example.com/mcp','https://a.example.com/mcp?token=secret','https://localhost/mcp','https://host.local./mcp'])assert.throws(()=>endpoint(u));
 assert.equal(endpoint(form.url).href,form.url);
 for(const ip of ['0.0.0.0','10.0.0.1','100.64.0.1','127.0.0.1','169.254.169.254','172.16.0.1','192.168.1.1','192.0.2.1','198.18.0.1','198.51.100.1','203.0.113.1','224.0.0.1','::1'])assert.equal(publicIPv4(ip),false,ip);
 assert.equal(publicIPv4('8.8.8.8'),true);
});
test('registry stores one provider with per-client read/write grants; revocation and drift fail closed',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-registry-'));try{
 const f=fixture(),key=randomBytes(32),path=join(dir,'registry.enc'),r=new Registry(path,key,f.transport);
 assert.deepEqual(await r.adminList(),[]);
 assert.equal((await r.preview(form.url,form.token)).length,2);
 await assert.rejects(()=>r.add({...form,tools:'delete'}));
 await r.add(form);
 assert.equal((await r.adminList())[0].enabled,false,'new integrations require an explicit enable decision');
 await r.setEnabled('custom-docs',true);
 assert.equal((await readFile(path)).includes(Buffer.from(form.token)),false);
 assert.equal((await r.adminList())[0].token,undefined);
 assert.equal((await r.list('other')).length,0);
 assert.equal((await r.list(form.client))[0].tools[0].inputSchema.type,'object');
 assert.equal(await r.test('custom-docs'),true);
 await r.setEnabled('custom-docs',false);
 assert.equal((await r.adminList())[0].enabled,false);
 assert.deepEqual(await r.list(form.client),[]);
 await assert.rejects(()=>r.call(form.client,'custom-docs','search',{}));
 assert.equal(f.calls,0);
 await r.setEnabled('custom-docs',true);

 await assert.rejects(()=>r.call('other','custom-docs','search',{}));
 await assert.rejects(()=>r.call(form.client,'custom-docs','delete',{}));
 assert.equal(f.calls,0);
 assert.deepEqual((await r.call(form.client,'custom-docs','search',{query:'test'})).result,['fixture result']);
 assert.equal(f.calls,1);
 await r.setGrant('custom-docs','second-client',['search']);
 assert.equal((await r.list('second-client')).length,1);
 assert.equal((await r.list('other')).length,0);
 await assert.rejects(()=>r.call('second-client','custom-docs','search',{},'write'));
 const writeForm={...form,name:'messaging',tools:'search,delete',writes:'delete',write_ack:'yes',client:'writer-client'};
 await r.add(writeForm);
 await r.setEnabled('custom-messaging',true);
 assert.equal(await r.test('custom-messaging'),true,'runtime health accepts a reviewed write-capable tool inventory');
 assert.equal((await r.list('writer-client'))[0].write_tools[0],'delete');
 await assert.rejects(()=>r.call('writer-client','custom-messaging','delete',{},'read'));
 await assert.rejects(()=>r.setGrant('custom-messaging','another-client',['search'],['delete']));
 await r.setGrant('custom-messaging','another-client',['search'],['delete'],true);
 assert.equal((await r.list('another-client'))[0].write_tools[0],'delete');
 assert.deepEqual((await r.call('writer-client','custom-messaging','delete',{},'write')).result,['fixture result']);
 const fresh=new Registry(path,key,f.transport);assert.equal((await fresh.list(form.client)).length,1);
 assert.ok((await fresh.adminList()).find(row=>row.name==='custom-docs').last_success_at,'successful connection checks are persisted');
 await assert.rejects(()=>new Registry(path,randomBytes(32),f.transport).load());
 f.tools=[{name:'search',description:'Changed',inputSchema:schema,annotations:{readOnlyHint:true}}];
 assert.equal(await r.test('custom-docs'),false);
 await assert.rejects(()=>r.call(form.client,'custom-docs','search',{}));
 assert.equal(f.calls,2);
 await r.remove('custom-docs');assert.equal((await fresh.list(form.client)).length,0);
 }finally{await rm(dir,{recursive:true,force:true});}
});
test('private broker requires dedicated secret and validates identity',async()=>{
 const server=broker({list:async c=>[{name:c}],call:async()=>{throw Error('forbidden')}},'fixture-secret');
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const url='http://127.0.0.1:'+server.address().port;
 const post=(path,token,body)=>fetch(url+path,{method:'POST',headers:{authorization:'Bearer '+token,'content-type':'application/json'},body:JSON.stringify(body)});
 try{
 assert.equal((await post('/list','bad',{client_id:'oauth-fixture'})).status,401);
 assert.equal((await post('/other','fixture-secret',{})).status,404);
 const r=await post('/list','fixture-secret',{client_id:'oauth-fixture'});assert.deepEqual(await r.json(),[{name:'oauth-fixture'}]);
 assert.equal((await post('/call','fixture-secret',{client_id:'oauth-fixture'})).status,400);
 }finally{await new Promise(r=>server.close(r));}
});

test('integration permission selection accepts multiple client principals without device routing',async()=>{
 const {resolveDestination}=await import('../src/mcp-registry.js');
 assert.deepEqual(resolveDestination({clients:['chatgpt','native-hermes']}),['chatgpt','native-hermes']);
 assert.throws(()=>resolveDestination({clients:['bad client']}));
 assert.throws(()=>resolveDestination({clients:[]}));
});
test('legacy client-bound registry records migrate to a central grant without losing access',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-registry-migration-'));
 try{
  const path=join(dir,'registry.enc'),key=randomBytes(32),legacy=new Registry(path,key,fixture().transport);
  await legacy.save([{name:'custom-legacy',url:'https://docs.example.com/mcp',client:'old-client',token:'fixture-token',tools:['search'],enabled:true,inventory:[{name:'search',description:'Search',inputSchema:schema}]}]);
  const migrated=new Registry(path,key,fixture().transport);
  await migrated.migrateLegacy();
  assert.equal((await migrated.list('old-client'))[0].read_tools[0],'search');
  const raw=await migrated.load();
  assert.equal(raw[0].client,undefined);
  assert.equal(raw[0].grants[0].client,'old-client');
  assert.equal(raw[0].inventory[0].read_only,true);
 }finally{await rm(dir,{recursive:true,force:true});}
});
test('owner provider credential is opt-in per client and never inherited by new grants',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-registry-credentials-'));
 try{
  const path=join(dir,'registry.enc'),key=randomBytes(32);let used=[];
  const transport=async(_url,token,fn)=>{used.push(token);return fn(async(method)=>method==='tools/list'?{tools:[{name:'search',description:'Search',inputSchema:schema,annotations:{readOnlyHint:true}}]}:{content:[{type:'text',text:'ok'}]});};
  const registry=new Registry(path,key,transport);
  await registry.add({name:'shared',url:'https://docs.example.com/mcp',client:['one','two'],credential_client:['one'],token:'owner-session-secret',tools:['search']});
  await registry.setEnabled('custom-shared',true);
  used=[];
  await registry.call('one','custom-shared','search',{});
  await registry.call('two','custom-shared','search',{});
  assert.deepEqual(used,['owner-session-secret','']);
  assert.equal((await registry.list('one'))[0].authenticated,true);
  assert.equal((await registry.list('two'))[0].authenticated,false);
 }finally{await rm(dir,{recursive:true,force:true});}
});
