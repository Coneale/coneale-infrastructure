import { randomBytes,createCipheriv,createDecipheriv,timingSafeEqual,createHash } from 'node:crypto';
import { readFile,writeFile,rename,unlink } from 'node:fs/promises';
import { createServer } from 'node:http';
import { endpoint,withMcp,discover } from './mcp-upstream.js';
import { refreshOAuthTokens, revokeOAuthToken } from './mcp-oauth.js';

function normalizeEndpointUrl(raw){const u=endpoint(raw);return `${u.origin}${u.pathname.replace(/\/+$/,'')||''}`;}

const clientPattern=/^[A-Za-z0-9_.:-]{1,160}$/;
const idPattern=/^[a-z][a-z0-9-]{1,39}$/;
const toolPattern=/^[A-Za-z0-9_.:-]{1,128}$/;
export function selection(form){
  const url=endpoint(String(form.url||'')).href;
  let name=String(form.name||'').trim();
  if(!name){const host=new URL(url).hostname.toLowerCase().replace(/^www\./,'').split('.')[0].replace(/[^a-z0-9-]/g,'-');name=(/^[a-z]/.test(host)?host:'mcp-'+host).slice(0,30).replace(/-+$/,'')+'-'+createHash('sha256').update(url).digest('hex').slice(0,8);}
  const client=String(form.client||'').trim(),token=String(form.token||'');
  const values=value=>Array.isArray(value)?value:typeof value==='string'?value.split(','):[];
  const tools=[...new Set(values(form.tools??form.tool).map(s=>String(s).trim()).filter(Boolean))];
  let clients;
  try{clients=Array.isArray(form.clients)?form.clients:Array.isArray(form.client)?form.client:JSON.parse(String(form.clients||'[]'));}catch{clients=String(form.clients||'').split(',').map(value=>value.trim()).filter(Boolean);}
  if(!clients.length&&client)clients=[client]; // Legacy owner form compatibility.
  clients=[...new Set(clients.map(value=>String(value).trim()))];
  let credentialClients;try{credentialClients=Array.isArray(form.credential_clients)?form.credential_clients:Array.isArray(form.credential_client)?form.credential_client:JSON.parse(String(form.credential_clients||form.credential_client||'[]'));}catch{credentialClients=String(form.credential_clients||form.credential_client||'').split(',').map(value=>value.trim()).filter(Boolean);}
  credentialClients=[...new Set(credentialClients.map(String))];
  if(credentialClients.some(value=>!clients.includes(value)))throw Error('Provider session use must be granted to a selected client');
  if(!idPattern.test(name)||!clients.length||clients.length>30||clients.some(value=>!clientPattern.test(value))||token.length>2048||/[\r\n\x00]/.test(token)||!tools.length||tools.length>100||tools.some(t=>!toolPattern.test(t)))throw Error('Invalid connection fields');
  const writes=[...new Set(values(form.writes??form.write).map(s=>String(s).trim()).filter(Boolean))];
  if(writes.some(tool=>!tools.includes(tool))||writes.length&&!['yes',true].includes(form.write_ack))throw Error('Write tools require explicit owner review');
  const explicitName=Boolean(String(form.name||'').trim());
  const oauth=(form.oauth&&typeof form.oauth==='object')?form.oauth:null;
  const authType=oauth?'oauth':(token?'bearer':'none');
  return {name:'custom-'+name,explicitName,url,token,auth_type:authType,oauth,transport:String(form.transport||'streamable_http'),inventorySelection:tools,clients,writes,credentialClients};
}
export class Registry {
  constructor(path,key,transport=withMcp){if(key.length!==32)throw Error('Invalid registry key');this.path=path;this.key=key;this.transport=transport;this.queue=Promise.resolve();}
  async load(){
    let raw;
    try{raw=await readFile(this.path)}catch(e){if(e.code==='ENOENT')return [];throw e;}
    if(raw.length>500000||raw.length<29)throw Error('Invalid registry file');
    const d=createDecipheriv('aes-256-gcm',this.key,raw.subarray(0,12));
    d.setAuthTag(raw.subarray(12,28));
    const data=JSON.parse(Buffer.concat([d.update(raw.subarray(28)),d.final()]).toString());
    if(!Array.isArray(data)||data.length>30)throw Error('Invalid registry data');
    for(const row of data){
      if(row&&Array.isArray(row.inventory))for(const item of row.inventory)if(item.read_only===undefined)item.read_only=true;
      if(row&&Array.isArray(row.tools)&&row.client&&!Array.isArray(row.grants)){
        row.grants=[{client:row.client,read_tools:[...row.tools],write_tools:[],use_owner_credential:!!row.token}];delete row.client;delete row.tools;
      }
    }
    return data;
  }
  async migrateLegacy(){await this.mutate(()=>{});}
  async save(rows){
    const nonce=randomBytes(12),c=createCipheriv('aes-256-gcm',this.key,nonce);
    const payload=Buffer.concat([c.update(JSON.stringify(rows)),c.final()]);
    const file=this.path+'.'+randomBytes(8).toString('hex')+'.tmp';
    try{await writeFile(file,Buffer.concat([nonce,c.getAuthTag(),payload]),{mode:0o600,flag:'wx'});await rename(file,this.path);}
    finally{await unlink(file).catch(()=>{});}
  }
  mutate(fn){const next=this.queue.then(async()=>{const rows=await this.load();await fn(rows);await this.save(rows);});this.queue=next.catch(()=>{});return next;}
  async _activeToken(row, refreshFn = refreshOAuthTokens) {
    if (row.oauth && row.oauth.access_token) {
      if (row.oauth.expires_at && row.oauth.refresh_token && Date.now() >= row.oauth.expires_at - 60000) {
        try {
          const refreshed = await refreshFn(row.oauth.meta, row.oauth.client, row.oauth.refresh_token);
          await this.mutate(rows => {
            const target = rows.find(item => item.name === row.name);
            if (target?.oauth) {
              target.oauth.access_token = refreshed.access_token;
              target.oauth.refresh_token = refreshed.refresh_token;
              target.oauth.expires_at = refreshed.expires_at;
              target.token = refreshed.access_token;
              target.last_error = null;
            }
          });
          return refreshed.access_token;
        } catch {
          await this.mutate(rows => {
            const target = rows.find(item => item.name === row.name);
            if (target) target.last_error = 'oauth_refresh_failed';
          });
          throw Error('Upstream HTTP 401');
        }
      }
      return row.oauth.access_token;
    }
    return row.token || '';
  }
  async preview(url,token){
    if(typeof token!=='string'||token.length>2048||/[\r\n\x00]/.test(token))throw Error('Invalid token');
    const tools=await this.transport(endpoint(url).href,token,discover);
    const rows=tools.map(({name,description,inputSchema,read_only})=>({name,description,inputSchema,read_only}));
    const encoded=JSON.stringify(rows);
    if(Buffer.byteLength(encoded)>64000||(token&&encoded.includes(token)))throw Error('Tool metadata withheld');
    return rows;
  }
  async add(form){
    const row=selection(form);
    const tokenForDiscovery=row.oauth?.access_token||row.token||'';
    const tools=await this.transport(row.url,tokenForDiscovery,discover);
    const approved=tools.filter(t=>row.inventorySelection.includes(t.name));
    if(approved.length!==row.inventorySelection.length||new Set(approved.map(t=>t.name)).size!==approved.length)throw Error('Every selected tool must be present in the discovered inventory');
    if(approved.some(t=>!t.read_only&&!row.writes.includes(t.name)))throw Error('Non-read-only tools require an explicit write grant');
    row.inventory=approved.map(({name,description,inputSchema,read_only})=>({name,description,inputSchema,read_only:read_only===true}));
    // Registration and authorization are separate owner decisions. A reviewed
    // tool grant does not silently activate the connection.
    row.enabled=false;
    row.created_at=new Date().toISOString();
    if(row.oauth?.access_token&&!row.token)row.token=row.oauth.access_token;
    if(Buffer.byteLength(JSON.stringify(row.inventory))>16000)throw Error('Tool schema inventory too large');
    row.grants=row.clients.map(client=>({client,read_tools:approved.filter(t=>t.read_only&&!row.writes.includes(t.name)).map(t=>t.name),write_tools:row.writes.filter(name=>approved.some(t=>t.name===name)),use_owner_credential:row.credentialClients.includes(client)}));
    const explicitName=row.explicitName;
    delete row.clients;delete row.writes;delete row.inventorySelection;delete row.credentialClients;delete row.explicitName;
    await this.mutate(rows=>{
      const norm=normalizeEndpointUrl(row.url);
      if(rows.some(r=>r.name===row.name||(!explicitName&&normalizeEndpointUrl(r.url)===norm)))throw Error('Connection already exists; remove first to replace');
      if(rows.length>=30)throw Error('Registry is full');
      rows.push(row);
    });
  }
  async remove(name){
    if(!/^custom-[a-z][a-z0-9-]{1,39}$/.test(name))throw Error('Invalid ID');
    let removed=null;
    await this.mutate(rows=>{const i=rows.findIndex(r=>r.name===name);if(i<0)throw Error('Unknown connection');removed=rows[i];rows.splice(i,1);});
    if(removed?.oauth?.meta&&removed?.oauth?.client){
      const tok=removed.oauth.refresh_token||removed.oauth.access_token;
      if(tok)await revokeOAuthToken(removed.oauth.meta,removed.oauth.client,tok).catch(()=>{});
    }
  }
  async setEnabled(name,enabled){
    if(typeof enabled!=='boolean')throw Error('Invalid connection state');
    await this.mutate(rows=>{
      const row=rows.find(r=>r.name===name);
      if(!row)throw Error('Unknown connection');
      row.enabled=enabled;
    });
  }
  async test(name){
    const row=(await this.load()).find(r=>r.name===name);
    if(!row)throw Error('Unknown connection');
    try{
      const activeToken=await this._activeToken(row);
      const current=await this.transport(row.url,activeToken,discover);
      const unchanged=row.inventory.every(approved=>current.some(tool=>tool.name===approved.name&&tool.read_only===approved.read_only
        &&tool.description===approved.description&&JSON.stringify(tool.inputSchema)===JSON.stringify(approved.inputSchema)));
      await this.mutate(rows=>{const target=rows.find(item=>item.name===name);if(target){target.last_checked_at=new Date().toISOString();if(unchanged){target.last_success_at=target.last_checked_at;target.last_error=null;}else target.last_error='tool_inventory_changed';}});
      return unchanged;
    }catch(error){
      await this.mutate(rows=>{const target=rows.find(item=>item.name===name);if(target){target.last_checked_at=new Date().toISOString();target.last_error=error?.message==='Upstream HTTP 401'?'authentication_required':'connection_failed';}});
      throw error;
    }
  }
  grants(row){return row.grants||((row.client&&Array.isArray(row.tools))?[{client:row.client,read_tools:row.tools,write_tools:[]}]:[]);}
  async adminList(){return (await this.load()).map(row=>({name:row.name,url:row.url,auth_type:row.auth_type||(row.oauth?'oauth':(row.token?'bearer':'none')),transport:row.transport||'streamable_http',enabled:row.enabled!==false,credential_configured:(typeof row.token==='string'&&row.token.length>0)||Boolean(row.oauth?.access_token),oauth_expires_at:row.oauth?.expires_at||null,created_at:row.created_at||null,last_checked_at:row.last_checked_at||null,last_success_at:row.last_success_at||null,last_error:row.last_error||null,tools:(row.inventory||[]).map(t=>({name:t.name,description:t.description,read_only:t.read_only===true})),clients:this.grants(row).map(g=>({client:g.client,read_tools:g.read_tools||[],write_tools:g.write_tools||[],uses_owner_credential:g.use_owner_credential===true}))}));}
  async list(client){return (await this.load()).filter(r=>r.enabled!==false).flatMap(row=>{
    const grant=this.grants(row).find(g=>g.client===client);if(!grant)return [];
    const allowed=[...new Set([...(grant.read_tools||[]),...(grant.write_tools||[])])];
    return [{name:row.name,configured:true,auth_type:row.auth_type||(row.oauth?'oauth':(row.token?'bearer':'none')),transport:row.transport||'streamable_http',allowed_tools:allowed,read_tools:grant.read_tools||[],write_tools:grant.write_tools||[],authenticated:grant.use_owner_credential===true,tools:(row.inventory||[]).filter(t=>allowed.includes(t.name))}];
  });}
  async setGrant(name,client,readTools,writeTools=[],writeAck=false,useOwnerCredential=false){
    if(!clientPattern.test(client)||!Array.isArray(readTools)||!Array.isArray(writeTools)||readTools.length+writeTools.length>100)throw Error('Invalid client permission');
    if(writeTools.length&&writeAck!==true)throw Error('Write tools require explicit owner review');
    const selected=[...readTools,...writeTools];if(new Set(selected).size!==selected.length||selected.some(tool=>!toolPattern.test(tool)))throw Error('Invalid tool permission');
    await this.mutate(rows=>{const row=rows.find(r=>r.name===name);if(!row)throw Error('Unknown connection');const inventory=row.inventory||[];
      if(readTools.some(tool=>!inventory.some(item=>item.name===tool&&item.read_only===true))||writeTools.some(tool=>!inventory.some(item=>item.name===tool)))throw Error('Permission does not match discovered tools');
      row.grants=this.grants(row).filter(g=>g.client!==client);if(selected.length)row.grants.push({client,read_tools:[...readTools],write_tools:[...writeTools],use_owner_credential:useOwnerCredential===true});delete row.client;delete row.tools;
    });
  }
  async call(client,name,tool,args,mode='read'){
    if(!args||typeof args!=='object'||Array.isArray(args)||Buffer.byteLength(JSON.stringify(args))>8192)throw Error('Invalid arguments');
    if(!['read','write'].includes(mode))throw Error('Invalid operation mode');
    const row=(await this.load()).find(r=>r.enabled!==false&&r.name===name&&this.grants(r).some(g=>g.client===client&&(mode==='read'?(g.read_tools||[]).includes(tool):(g.write_tools||[]).includes(tool))));
    if(!row)throw Error('Tool not authorized for this client');
    const grant=this.grants(row).find(g=>g.client===client);
    const upstreamToken=grant?.use_owner_credential?await this._activeToken(row):'';
    try{return await this.transport(row.url,upstreamToken,async send=>{
      const tools=await discover(send),current=tools.find(t=>t.name===tool),approved=row.inventory.find(t=>t.name===tool);
      if(!current||JSON.stringify(current.inputSchema)!==JSON.stringify(approved.inputSchema)||current.description!==approved.description||current.read_only!==approved.read_only)throw Error('Tool changed; owner must review again');
      const result=await send('tools/call',{name:tool,arguments:args});
      const clean={integration:name,tool,is_error:!!result.isError,result:result.structuredContent??(result.content||[]).filter(x=>x.type==='text').map(x=>String(x.text))};
      let output=JSON.stringify(clean);
      if(upstreamToken&&output.includes(upstreamToken))throw Error('Credential-like output withheld');
      if(Buffer.byteLength(output)>64000)throw Error('Result exceeds limit');
      return clean;
    }).then(async result=>{await this.mutate(rows=>{const target=rows.find(item=>item.name===name);if(target){target.last_checked_at=new Date().toISOString();target.last_success_at=target.last_checked_at;target.last_error=null;}});return result;});
    }catch(error){await this.mutate(rows=>{const target=rows.find(item=>item.name===name);if(target){target.last_checked_at=new Date().toISOString();target.last_error=error?.message==='Upstream HTTP 401'?'authentication_required':'connection_failed';}});throw error;}
  }
  async migrateNativeConnections(entries, defaultClients = []) {
    const summary = { migrated: [], skipped: [] };
    if (!Array.isArray(entries)) return summary;
    for (const entry of entries) {
      try {
        const url = endpoint(String(entry.url || '')).href;
        const norm = normalizeEndpointUrl(url);
        const existing = await this.load();
        if (existing.some(r => normalizeEndpointUrl(r.url) === norm)) {
          summary.skipped.push({ url, reason: 'already_registered' });
          continue;
        }
        const tools = (entry.tools || []).filter(t => toolPattern.test(t));
        const writes = (entry.writes || []).filter(t => tools.includes(t));
        if (!tools.length || !defaultClients.length) {
          summary.skipped.push({ url, reason: 'missing_tools_or_clients' });
          continue;
        }
        await this.add({
          url,
          name: entry.name || '',
          token: entry.bearer || '',
          oauth: entry.oauth || null,
          tools,
          writes,
          write_ack: writes.length > 0,
          clients: defaultClients,
          credential_clients: (entry.bearer || entry.oauth) ? defaultClients : [],
        });
        summary.migrated.push({ url, name: entry.name || norm });
      } catch {
        summary.skipped.push({ url: String(entry?.url || ''), reason: 'invalid_or_unreachable' });
      }
    }
    return summary;
  }
}
export function broker(registry,token){
  let active=0;
  return createServer(async(req,res)=>{
    const given=Buffer.from(req.headers.authorization||''),expected=Buffer.from('Bearer '+token);
    res.setHeader('content-type','application/json');res.setHeader('cache-control','no-store');
    if(given.length!==expected.length||!timingSafeEqual(given,expected)){res.writeHead(401).end('{}');return;}
    if(req.method!=='POST'||!['/list','/call'].includes(req.url)){res.writeHead(404).end('{}');return;}
    if(active>=2){res.writeHead(429).end('{}');return;}
    active++;
    try{
      let bytes=0;const chunks=[];
      for await(const b of req){bytes+=b.length;if(bytes>12000){res.writeHead(413).end('{}');return;}chunks.push(b);}
      const body=JSON.parse(Buffer.concat(chunks));
      if(!clientPattern.test(body.client_id||''))throw Error('Invalid client');
      const result=req.url==='/list'?await registry.list(body.client_id):await registry.call(body.client_id,body.name,body.tool,body.arguments,body.mode||'read');
      const output=JSON.stringify(result);if(Buffer.byteLength(output)>96000)throw Error("Registry inventory exceeds limit");res.end(output);
    }catch{res.writeHead(400).end('{"error":"Integration unavailable or not authorized"}');}
    finally{active--;}
  });
}

export function resolveDestination(form){
 let values=form.clients??(Array.isArray(form.client)?form.client:form.client?[form.client]:[]);if(!Array.isArray(values)){try{values=JSON.parse(String(values));}catch{values=String(values).split(',').map(value=>value.trim()).filter(Boolean);}}
 if(!values.length||values.length>30||values.some(id=>!clientPattern.test(String(id))))throw Error('Invalid integration client permissions');
 return [...new Set(values.map(String))];
}
