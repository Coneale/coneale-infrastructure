import { request } from 'node:http';
import { createHash } from 'node:crypto';
import { escapeHtml as e } from './interaction-ui.js';
const path='/pi/auth/connections';
const socketPath='/run/coneale-native-mcp/admin.sock';

export function nativeRequest(body,send=request){
 return new Promise((resolve,reject)=>{
  const raw=JSON.stringify(body);
  if(Buffer.byteLength(raw)>8192)return reject(Error('Request too large'));
  const req=send({socketPath,path:'/action',method:'POST',headers:{'content-type':'application/json','content-length':Buffer.byteLength(raw)}},res=>{
   const chunks=[];let size=0;
   res.on('data',c=>{size+=c.length;if(size>96000){res.destroy();reject(Error('Response too large'));}else chunks.push(c);});
   res.on('error',reject);
   res.on('end',()=>{try{if(res.statusCode!==200)throw Error('Operation rejected');resolve(JSON.parse(Buffer.concat(chunks)));}catch(err){reject(err);}});
  });
  req.setTimeout(35000,()=>req.destroy(Error('Native operation timed out')));
  req.on('error',reject);req.end(raw);
 });
}

const slug=/^[a-z][a-z0-9-]{1,31}$/;
const tool=/^[A-Za-z0-9_.:-]{1,128}$/;
export function nativeForm(form){
 const operation=String(form.operation||'').replace(/^native-/,'');
 if(!['create','discover','authorize','cancel','select','enable','disable','remove'].includes(operation))throw Error('Unknown operation');
 if(operation==='cancel')return {operation};
 let name=String(form.name||'').trim();
 if(operation==='create'&&!name){
  const url=new URL(String(form.url||''));
  const host=url.hostname.toLowerCase().replace(/^www\./,'').split('.')[0].replace(/[^a-z0-9-]/g,'-').replace(/^-+|-+$/g,'');
  const stem=/^[a-z]/.test(host)?host:'mcp-'+host;
  name=stem.slice(0,20).replace(/-+$/,'')+'-'+createHash('sha256').update(url.href).digest('hex').slice(0,8);
 }
 if(!slug.test(name))throw Error('Invalid name');
 const result={operation,name};
 if(operation==='create'){
  result.url=String(form.url||'');
  result.auth=String(form.auth||'oauth');
  result.bearer=String(form.bearer||'');
 }
 if(operation==='select'){
  for(const [prefix,key] of [['read:','reads'],['write:','writes']]){
   result[key]=Object.keys(form).filter(k=>k.startsWith(prefix)&&form[k]==='yes').map(k=>k.slice(prefix.length));
   if(result[key].some(n=>!tool.test(n)))throw Error('Invalid tool');
  }
  result.write_ack=form.write_ack==='yes';
 }
 return result;
}

export function providerAuthorizationUrl(flow){
 if(flow?.status!=='authorization_required')return null;
 try{const u=new URL(flow.authorization_url);
  if(u.protocol!=='https:'||u.username||u.password||u.port||!u.hostname.includes('.')||u.hash||u.href.length>8192)return null;
  return u.href;
 }catch{return null;}
}
export async function startNativeConnection(request,send=nativeRequest,pause=ms=>new Promise(resolve=>setTimeout(resolve,ms))){
 await send(request);
 if(request.auth!=='oauth')return {tools:(await send({operation:'discover',name:request.name})).tools};
 const started=await send({operation:'authorize',name:request.name});
 let flow=started.flow;
 for(let i=0;i<12;i++){
  if(flow?.name!==request.name)break;
  const url=providerAuthorizationUrl(flow);
  if(url)return {url};
  if(['completed','success','error','failed','cancelled'].includes(flow.status))break;
  await pause(500);
  flow=(await send({operation:'list'})).flow;
 }
 return {pending:true};
}
export function callbackRequest(name,params){
 if(!name.startsWith('coneale-admin-')||!slug.test(name.slice(14)))throw Error('Invalid callback');
 const result={operation:'callback',name:name.slice(14)};
 for(const [k,v] of Object.entries(params)){
  if(!['code','state','error','iss','error_description','error_uri'].includes(k)||typeof v!=='string'||v.length>4096)throw Error('Invalid callback');
  if(['code','state','error','iss'].includes(k))result[k]=v;
 }
 if(!result.state||!!result.code===!!result.error)throw Error('Invalid callback');
 return result;
}
const form=(name,body)=>'<form method="post" action="'+path+'"><input type="hidden" name="csrf" value="{{CSRF}}">'+(name?'<input type="hidden" name="name" value="'+e(name)+'">':'')+body+'</form>';
const btn=(op,label,primary=false)=>'<button class="'+(primary?'primary':'secondary')+'" name="operation" value="native-'+op+'">'+e(label)+'</button>';
const input=(name,label,opts='')=>'<div class="field"><label for="native-'+name+'">'+e(label)+'</label><input id="native-'+name+'" name="'+name+'" '+opts+'></div>';

export function renderNative(data,preview=null,notice='',options={}){
 let html='<section id="native-connectors" class="integration-list"><p>Previously registered sessions remain available while their authorization is migrated safely.</p>';
 if(notice)html+='<p role="status">'+e(notice)+'</p>';
 if(!data)return html+'<p role="alert">Native connector manager is not installed or unavailable. Shared connections remain independent.</p></section>';
 const flow=data.flow||{};
 if(flow.status&&flow.status!=='none'){
  let link='';
  try{const url=new URL(flow.authorization_url);if(url.protocol==='https:'&&!url.username&&!url.password)link='<p><a rel="noreferrer noopener" href="'+e(url.href)+'">Authorize with provider</a></p>';}catch{}
  html+='<section class="panel"><h2>Provider authorization</h2><p>'+e(flow.name)+' · '+e(flow.status)+'</p>'+link+'<p><a href="'+path+'#native-connectors">Check authorization status</a></p>'+form('',btn('cancel','Cancel authorization'))+'</section>';
 }

 for(const row of data.connections||[]){
  const actions=btn('discover','Discover / test tools')+(row.auth==='oauth'&&!row.enabled?btn('authorize','Authorize / reconnect'):'')+btn(row.enabled?'disable':'enable',row.enabled?'Disable':'Enable')+(!row.enabled?btn('remove','Remove local connection'):'');
  html+='<section class="panel"><h2>'+e(row.name)+'</h2><p>'+e(row.url)+'</p><p>'+e(row.auth)+' · '+(row.enabled?'Enabled for next session':'Disabled')+'</p><p>Selected tools: '+e((row.tools||[]).join(', ')||'None')+'</p><p>Write-capable: '+e((row.writes||[]).join(', ')||'None')+'</p>'+form(row.name,'<div class="actions">'+actions+'</div>')+'</section>';
 }
 if(preview){
  const selected=(data.connections||[]).find(r=>r.name===preview.name);
  const rows=preview.tools.map(t=>'<li><label class="permission-check"><input type="checkbox" name="'+(t.read_only?'read:':'write:')+e(t.name)+'" value="yes" '+(selected?.tools?.includes(t.name)?'checked':'')+'><span><strong>'+e(t.name)+'</strong><small>'+e(t.read_only?'Read-only hint':'Write-capable · approval required')+'</small><small>'+e(t.description)+'</small></span></label></li>').join('');
  html+='<section class="panel"><h2>Review tools · '+e(preview.name)+'</h2>'+form(preview.name,'<ul class="permissions">'+rows+'</ul><label class="permission-check"><input type="checkbox" name="write_ack" value="yes"><span>Allow selected write-capable tools subject to native approval policy.</span></label>'+btn('select','Save tool selection',true))+'</section>';
 }

 if(options.showAdd!==false)html+='<section class="native-add"><h2>Add a connection</h2><p>Paste the MCP server URL. OAuth opens the provider’s sign-in page; no password or token needs to be pasted here.</p>'+form('',input('url','MCP server URL','required type="url" maxlength="2048" placeholder="https://service.example.com/mcp"')+'<details class="native-advanced"><summary>Advanced options · manual credentials</summary>'+input('name','Connection name (optional)','pattern="[a-z][a-z0-9-]{1,31}" maxlength="32" placeholder="Generated from server URL"')+'<div class="field"><label for="native-auth">Authentication</label><select id="native-auth" name="auth"><option value="oauth" selected>OAuth — sign in with provider</option><option value="none">No authentication</option><option value="header">Manual bearer token</option></select></div>'+input('bearer','Bearer credential (only for manual authentication)','type="password" autocomplete="off" maxlength="2048"')+'</details>'+btn('create','Connect',true))+'<p class="hint">The connection stays disabled until you review and enable its tools. Only connect services you trust.</p></section>';
 html+='</section>';
 return html;
}
