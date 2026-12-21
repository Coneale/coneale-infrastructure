// This service credential is confined to the auth server and loopback management API.
import {readFile,lstat} from 'node:fs/promises';
const operations={providers:['GET','providers'],providerSave:['PUT','providers'],providerDelete:['DELETE','providers'],test:['POST','test'],models:['GET','models'],routes:['GET','routes'],routeSave:['PUT','routes'],routeDelete:['DELETE','routes'],keys:['GET','keys'],keyCreate:['POST','keys'],keyAccess:['PUT','key-access'],keyPermissions:['PUT','key-permissions'],keyRevoke:['POST','revoke'],health:['GET','health'],usage:['GET','usage'],failures:['GET','failures'],release:['GET','release']};
export function createGatewayClient({tokenFile=process.env.CONEALE_GATEWAY_MANAGEMENT_TOKEN_FILE,base='http://127.0.0.1:18103',fetcher=fetch}={}){
 const u=new URL(base);if(u.protocol!=='http:'||u.hostname!=='127.0.0.1'||u.username||u.password||u.pathname!=='/'||u.search||u.hash)throw Error('Gateway management must use IPv4 loopback');
 return async function gateway(operation,payload){
  if(!Object.hasOwn(operations,operation))return {ok:false,status:400,error:'Unsupported Gateway operation'};
  if(!tokenFile)return {ok:false,status:503,error:'Gateway management is not provisioned'};
  try{
   const stat=await lstat(tokenFile);if(!stat.isFile()||(stat.mode&0o077)!==0||stat.size>8192)throw Error('Unsafe credential permissions');
   const token=(await readFile(tokenFile,'utf8')).trim();if(token.length<32)throw Error('Invalid service credential');
   const [method,path]=operations[operation];
   const res=await fetcher(base+'/management/'+path,{method,headers:{authorization:'Bearer '+token,'content-type':'application/json',accept:'application/json'},body:payload===undefined?undefined:JSON.stringify(payload),redirect:'error',signal:AbortSignal.timeout(35000)});
   if(!res.ok){await res.body?.cancel();return {ok:false,status:res.status,error:'Gateway rejected the operation (HTTP '+res.status+'). Check its service audit using the request ID.',requestId:res.headers.get('x-request-id')};}
   const reader=res.body.getReader();let size=0;const chunks=[];try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>2*1024*1024){await reader.cancel();throw Error('Response limit');}chunks.push(Buffer.from(value));}}finally{reader.releaseLock();}
   return {ok:true,status:res.status,data:JSON.parse(Buffer.concat(chunks).toString('utf8')),requestId:res.headers.get('x-request-id')};
  }catch{return {ok:false,status:503,error:'Gateway management is unavailable. Check the dedicated service and credential provisioning.'};}
 };
}
export const gatewayManagement=createGatewayClient({base:process.env.NODE_ENV==='test'&&process.env.CONEALE_TEST_GATEWAY_BASE||'http://127.0.0.1:18103'});
export function gatewayForm(body){
 const list=value=>String(value||'').split(/[\n,]/).map(x=>x.trim()).filter(Boolean);
 const action=String(body?.action||'');let payload;
 const required=value=>{if(typeof value!=='string'||!value.trim()||value.length>8192)throw Error('Required field is missing or too long');return value.trim();};
 if(['providerDelete','routeDelete','keyRevoke','test'].includes(action)&&body.confirm!=='yes')throw Error('Confirm this operation first');
 switch(action){
  case 'providerSave':payload={name:required(body.name),type:required(body.type),models:list(body.models),models_mode:'allowlist',enabled:body.enabled==='yes'};if(body.base_url)payload.base_url=required(body.base_url);if(body.api_key)payload.api_keys=[required(body.api_key)];break;
  case 'providerDelete':payload={name:required(body.name)};break;
  case 'test':payload={model:required(body.model)};break;
  case 'routeSave':payload={source:required(body.source),strategy:required(body.strategy),targets:list(body.targets).map(model=>({model})),failover:body.failover==='yes',session_affinity:true};break;
  case 'routeDelete':payload={source:required(body.source)};break;
  case 'keyCreate':payload={name:required(body.name),allowed_models:list(body.allowed_models),api_access:list(body.api_access||'standard')};if(body.expires_at){const d=new Date(body.expires_at);if(!Number.isFinite(d.getTime()))throw Error('Invalid expiry');payload.expires_at=d.toISOString();}break;
  case 'keyAccess':payload={id:required(body.id),api_access:list(body.api_access)};break;
  case 'keyPermissions':payload={id:required(body.id),allowed_models:list(body.allowed_models)};break;
  case 'keyRevoke':payload={id:required(body.id)};break;
  default:throw Error('Unsupported Gateway operation');
 }
 return {action,payload};
}
