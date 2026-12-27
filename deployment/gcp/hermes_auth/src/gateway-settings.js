import {escapeHtml as e} from './interaction-ui.js';
const root='/pi/auth/settings/gateway';
export const gatewaySections=['overview','providers','models','routes','keys','usage','failures','health','releases'];
const text=v=>e(String(v??''));
const input=(name,label,value='',type='text',hint='')=>'<label>'+e(label)+'<input name="'+name+'" type="'+type+'" value="'+text(value)+'"'+(type==='password'?' autocomplete="new-password"':'')+'></label>'+(hint?'<p class="hint">'+e(hint)+'</p>':'');
const area=(name,label,value='')=>'<label>'+e(label)+'<textarea name="'+name+'" rows="3" style="width:100%;max-width:100%;padding:10px;background:var(--raised);color:var(--white);border:1px solid var(--border);border-radius:7px">'+text(value)+'</textarea></label>';
const check=(name,label,checked=false)=>'<label class="permission-check"><input type="checkbox" name="'+name+'" value="yes"'+(checked?' checked':'')+'><span>'+e(label)+'</span></label>';
const form=(action,body,button,primary=false)=>'<form method="post" action="'+root+'"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="action" value="'+action+'">'+body+'<div class="actions"><button'+(primary?' class="primary"':'')+'>'+e(button)+'</button></div></form>';
const apiAccess=(value='standard')=>'<label>API access<select name="api_access">'+['standard','openai','anthropic','gemini','info'].map(v=>'<option value="'+v+'"'+(v===value?' selected':'')+'>'+v+'</option>').join('')+'</select></label>';
const hidden=(name,value)=>'<input type="hidden" name="'+name+'" value="'+text(value)+'">';
const inspect=value=>'<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:480px;overflow:auto">'+text(JSON.stringify(value,null,2))+'</pre>';
function routeForm(r={}){return form('routeSave',input('source','Alias ID',r.source||'')+area('targets','Targets, highest priority first (one provider/model per line)',(r.targets||[]).map(t=>t.model).join('\n'))+'<label>Routing<select name="strategy"><option value="failover"'+(r.strategy!=='round_robin'?' selected':'')+'>Priority failover</option><option value="round_robin"'+(r.strategy==='round_robin'?' selected':'')+'>Round robin</option></select></label>'+check('failover','Allow fallback before output',r.failover!==false),'Save alias',true);}
function providerForm(p={}){return form('providerSave',input('name','Provider name',p.name)+input('type','Provider type',p.type||'openai')+input('base_url','HTTPS endpoint',p.base_url||'','url')+area('models','Models (one exact ID per line)',(p.models||[]).join('\n'))+input('api_key',p.name?'Replace credential (leave blank to preserve)':'API credential','','password','Stored only in the encrypted Gateway database; never returned to this page.')+check('enabled','Enable this provider',!!p.enabled),'Save provider',true);}
export function renderGatewaySettings(status,{section='overview',result=null,notice='',issued=null}={}){
 if(!gatewaySections.includes(section))section='overview';
 let body='<div class="gateway-settings"><p><a href="/pi/auth/settings">Settings</a> / Coneale Gateway</p><nav aria-label="Gateway settings">'+gatewaySections.map(s=>'<a href="'+root+'/'+s+'"'+(s===section?' aria-current="page"':'')+'>'+e(s[0].toUpperCase()+s.slice(1))+'</a>').join('')+'</nav>';
 if(notice)body+='<p class="notice" role="status">'+e(notice)+'</p>';
 if(issued?.value){body+='<section class="panel"><h2>Save your new API key</h2><p>This key is shown only in this response. Store it securely; it will not be shown in the key list. Existing keys remain active until you explicitly revoke them.</p><code style="overflow-wrap:anywhere">'+text(issued.value)+'</code></section>';}
 const data=result?.data;
 if(section!=='overview'&&!result?.ok){
  body+='<p class="error">'+e(result?.error||'Gateway management is not available')+'</p>';
  body+='<section class="panel"><h2>Live Inference administration is not connected</h2><p>The running Coneale Inference deployment is the Python service on <span class="mono">coneale-tasks</span>. These management forms target a separate GoModel management listener on loopback port <span class="mono">18103</span>, which is not the active production provider database. That listener is intentionally not provisioned for the current Python release.</p><p>Your working provider credentials remain in the live Inference database. Successful model requests and credential decryption are independent of this owner-console adapter.</p><p>Do not use provider, route or key forms until a Python-backed management adapter is deployed and verified.</p></section>';
}
 if(section==='overview'){
  const release=status?.installed_release;body+='<section><h2>Inference subsystem</h2><p>Independent services, credentials, data and signed releases. Gateway does not receive access to Coneale messages, memory or device credentials.</p><dl><dt>Local service</dt><dd>'+text(status?.health||'unavailable')+'</dd><dt>Reported release</dt><dd class="mono">'+text(release?.source_revision||'No installed release reported')+'</dd><dt>Upstream runtime</dt><dd>'+text(release?.upstream_version||'Not reported')+'</dd><dt>Inference acceptance</dt><dd>Not tested by this status page</dd></dl><p>CLI/API base: <code>https://ai.bchbenjamin.in</code>. Existing <code>/codex</code> and <code>/claude</code> paths remain reserved for inference.</p></section>';
 }else if(section==='providers'){
  body+='<h2>Providers</h2>';
  if(result?.ok){
  if(Array.isArray(data))for(const p of data)body+='<details class="panel"><summary>'+text(p.name)+' · '+text(p.type)+' · '+(p.enabled?'Enabled':'Disabled')+'</summary>'+(p.managed===false?'<p>This provider is managed by Gateway configuration. Change it through an approved configuration release.</p>':providerForm(p)+form('providerDelete',hidden('name',p.name)+check('confirm','Remove this provider'),'Remove provider'))+'</details>';
  body+='<details class="panel"><summary>Add provider</summary>'+providerForm()+'</details>'+form('test',input('model','Exact provider/model to test')+check('confirm','Send a one-token test request using the configured provider (may use paid quota)'),'Test inference');
  }
 }else if(section==='routes'){
  body+='<h2>Aliases and routing</h2><p>Targets are tried in the listed priority order for failover. Session affinity is retained. No fallback is replayed after partial output.</p>';
  if(result?.ok){
  if(Array.isArray(data))for(const route of data)body+='<details class="panel"><summary>'+text(route.source)+'</summary>'+routeForm(route)+form('routeDelete',hidden('source',route.source)+check('confirm','Remove this alias'),'Remove alias')+'</details>';
  body+='<details class="panel"><summary>Add alias</summary>'+routeForm()+'</details>';
  }
 }else if(section==='keys'){
  body+='<h2>Inference API keys</h2><p>Keys created here cannot administer the Gateway. Empty model restrictions allow all models available to the key. For rotation, issue and test a replacement before revoking the old key.</p>';
  if(result?.ok){
  if(Array.isArray(data))for(const k of data)body+='<details class="panel"><summary>'+text(k.name)+' · '+(k.active?'Active':'Inactive')+'</summary><p>'+text(k.redacted_value)+' · Expires: '+text(k.expires_at||'No expiry')+'</p>'+form('keyPermissions',hidden('id',k.id)+area('allowed_models','Allowed models',(k.allowed_models||[]).join('\n')),'Save permissions')+form('keyAccess',hidden('id',k.id)+apiAccess((k.api_access||[])[0]),'Save API access')+form('keyCreate',input('name','Replacement key name',k.name+' replacement')+hidden('allowed_models',(k.allowed_models||[]).join('\n'))+hidden('expires_at',k.expires_at||'')+hidden('api_access',(k.api_access||['standard']).filter(x=>['standard','openai','anthropic','gemini','info'].includes(x)).join(',')),'Issue replacement (old key stays active)')+(k.active?form('keyRevoke',hidden('id',k.id)+check('confirm','Revoke this key immediately'),'Revoke key'):'')+'</details>';
  body+=form('keyCreate',input('name','Key name')+area('allowed_models','Allowed models (optional)')+input('expires_at','Expiry (optional)','','datetime-local')+apiAccess(),'Create key',true);
  }
 }else if(section==='models'){body+='<h2>Registered models</h2><p>Register provider models from Providers; configure aliases and priority from Routes.</p>'+(data?inspect(data):'');
 }else if(section==='usage'){body+='<h2>Usage · last seven days</h2>'+(data?inspect(data):'');
 }else if(section==='failures'){body+='<h2>Request outcomes · last seven days</h2>'+(data?inspect(data):'');
 }else if(section==='health'){body+='<h2>Provider health and diagnostics</h2>'+(data?inspect(data):'');
 }else if(section==='releases'){body+='<h2>Installed release</h2>'+(data?inspect(data):'')+'<p>Gateway updates and rollback require a signed, exact-release maintenance operation and independent owner approval. Management credentials cannot install binaries or restart services.</p><a href="/pi/auth/approvals">Review approvals</a><p>Gateway-specific deployment activation remains unavailable until its approved maintenance action is provisioned.</p>';}
 return body+'</div>';
}
