// Dedicated Coneale admin ingress. No OAuth issuer, introspection or MCP proxy.
const LEGACY_ORIGIN='https://coneale.bchbenjamin.in';
const APP_ORIGIN='https://ai.bchbenjamin.in';
// Call the Oracle tunnel origin directly. Routing this Worker back through the
// public relay re-enters the relay's path Worker and can fail with Cloudflare
// error 1033 instead of reaching the admin application.
const UPSTREAM='https://coneale-origin.bchbenjamin.in';
const ALLOWED_REDIRECT_ORIGINS=new Set([UPSTREAM,'https://relay-gcp.bchbenjamin.in',LEGACY_ORIGIN,APP_ORIGIN]);
const GATEWAY_SECTIONS=['overview','providers','models','routes','keys','usage','failures','health','releases'];
const GET=new Set(GATEWAY_SECTIONS.map(s=>'/pi/auth/settings/gateway/'+s));
for(const p of [
  '/pi/auth/sessions','/pi/auth/connections','/pi/auth/connections/oauth/callback',
  '/pi/auth/overview','/pi/auth/nodes','/pi/auth/cloud','/pi/auth/tasks',
  '/pi/auth/workflows','/pi/auth/browser','/pi/auth/gateway','/pi/auth/settings','/pi/auth/settings/gateway',
  '/pi/auth/skills','/pi/auth/approvals',
])GET.add(p);
const POST=new Set([
  '/pi/auth/nodes',
  '/pi/auth/settings/gateway','/pi/auth/sessions/login','/pi/auth/sessions/change','/pi/auth/sessions/logout',
  '/pi/auth/connections','/pi/auth/cloud','/pi/auth/tasks','/pi/auth/workflows','/pi/auth/browser',
  '/pi/auth/approvals/login','/pi/auth/approvals/logout',
]);
const SAFE_PATH_QUERIES={
  '/pi/auth/tasks': new Set(['task_id','status']),
  '/pi/auth/nodes': new Set(['target_node','required_capabilities','required_tools','require_browser','require_desktop']),
  '/pi/auth/connections': new Set(['view','prefill']),
};
const COOKIES=new Set(['__Host-hermes-grant-admin','__Host-hermes-grant-admin.sig','__Host-hermes-owner-csrf','__Host-hermes-owner-csrf.sig']);
function error(status){return new Response('Request unavailable',{status,headers:{'cache-control':'no-store','content-type':'text/plain;charset=utf-8'}});}
export async function handle(request,upstreamFetch=fetch,ORIGIN=LEGACY_ORIGIN){
  if(![LEGACY_ORIGIN,APP_ORIGIN].includes(ORIGIN))return error(404);
  const url=new URL(request.url);
  if(url.origin!==ORIGIN)return error(404);
  if(request.method==='GET'&&!url.search&&['/pi/auth','/pi/auth/','/pi/auth/login'].includes(url.pathname)){
    return new Response(null,{status:303,headers:{location:'/pi/auth/sessions','cache-control':'no-store','referrer-policy':'no-referrer'}});
  }
  if(/^\/pi\/auth\/connections\/callback\/coneale-admin-[a-z][a-z0-9-]{1,31}$/.test(url.pathname)){
    if(request.method!=='GET'||url.search.length>8192)return error(400);
    const params=url.searchParams;
    const keys=[...params.keys()];
    if(new Set(keys).size!==keys.length||keys.some(k=>!['code','state','error','iss','error_description','error_uri'].includes(k))||!params.get('state')||!!params.get('code')===!!params.get('error'))return error(400);
    const result=await upstreamFetch(UPSTREAM+url.pathname+url.search,{method:'GET',cache:'no-store',redirect:'manual',headers:{'accept':'text/plain'}});
    if(result.status!==200)return error(400);
    return new Response('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Return to Coneale</title><main><h1>Authorization received</h1><p>Return to Coneale to check the connection and review its tools.</p><a href="/pi/auth/connections#native-connectors">Return to Coneale</a></main></html>',{headers:{'content-type':'text/html;charset=utf-8','content-security-policy':"default-src 'none'; base-uri 'none'; frame-ancestors 'none'",'cache-control':'no-store','referrer-policy':'no-referrer','x-frame-options':'DENY'}});
  }
  if(url.search){
    const tracking=new Set(['utm_source','utm_medium','utm_campaign','utm_term','utm_content','utm_id']);
    const allowedParams=SAFE_PATH_QUERIES[url.pathname];
    const keys=[...url.searchParams.keys()];
    const allTracking=keys.every(key=>tracking.has(key));
    const allAllowed=Boolean(allowedParams&&keys.every(key=>allowedParams.has(key)));
    if(request.method!=='GET'||(!allTracking&&!allAllowed))return error(404);
    if(allTracking&&(url.pathname==='/'||GET.has(url.pathname))){
      return new Response(null,{status:303,headers:{location:url.pathname,'cache-control':'no-store','referrer-policy':'no-referrer'}});
    }
  }
  const isGet=request.method==='GET'&&GET.has(url.pathname);
  const isPost=request.method==='POST'&&POST.has(url.pathname);
  if(!isGet&&!isPost)return error(404);
  if(isPost&&(request.headers.get('origin')!==ORIGIN||!request.headers.get('content-type')?.startsWith('application/x-www-form-urlencoded')))return error(403);
  const headers=new Headers();
  const cookie=(request.headers.get('cookie')||'').split(';').map(s=>s.trim()).filter(s=>COOKIES.has(s.split('=')[0])).join('; ');
  if(cookie)headers.set('cookie',cookie);
  let body,operation;
  if(isPost){
    const reader=request.body?.getReader();if(!reader)return error(400);
    let size=0;const parts=[];
    try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.byteLength;if(size>8192){await reader.cancel();return error(413);}parts.push(value);}}
    finally{reader.releaseLock();}
    body=new Uint8Array(size);let pos=0;for(const p of parts){body.set(p,pos);pos+=p.byteLength;}
    const fields=new URLSearchParams(new TextDecoder().decode(body));
    operation=fields.getAll('operation').length===1?fields.get('operation'):null;
    headers.set('origin',ORIGIN);headers.set('content-type',request.headers.get('content-type'));
  }
  const forwardSearch=(url.pathname==='/pi/auth/connections/oauth/callback'||Boolean(SAFE_PATH_QUERIES[url.pathname]))?url.search:'';
  const upstreamUrl=UPSTREAM+url.pathname+forwardSearch;
  const response=await upstreamFetch(upstreamUrl,{method:request.method,headers,body,cache:'no-store',redirect:'manual'});
  const out=new Headers();
  for(const key of ['content-type','content-security-policy','x-content-type-options','x-frame-options','referrer-policy'])if(response.headers.has(key))out.set(key,response.headers.get(key));
  out.set('cache-control','no-store');out.set('x-frame-options','DENY');out.set('referrer-policy','same-origin');
  const location=response.headers.get('location');
  if(location){
    const target=new URL(location,UPSTREAM);
    if(isPost&&url.pathname==='/pi/auth/connections'&&(operation==='native-create'||operation==='oauth-start')&&response.status===303&&response.headers.get('X-Coneale-Provider-Authorization')==='1'){
      if(target.protocol!=='https:'||target.username||target.password||target.port||!target.hostname.includes('.')||target.hash||target.href.length>8192)return error(502);
      out.set('location',target.href);out.set('referrer-policy','no-referrer');
    }else{
      if(!ALLOWED_REDIRECT_ORIGINS.has(target.origin)||!GET.has(target.pathname)||target.search||target.hash)return error(502);
      out.set('location',target.pathname);
    }
  }
  const cookies=typeof response.headers.getAll==='function'?response.headers.getAll('Set-Cookie'):response.headers.getSetCookie?.();
  if(response.headers.has('set-cookie')&&!cookies)return error(502);
  for(const line of cookies||[]){
    const name=line.split('=')[0];
    if(COOKIES.has(name)&&!/(?:^|;)\s*domain\s*=/i.test(line))out.append('set-cookie',line);
  }
  return new Response(response.body,{status:response.status,headers:out});
}
export default {
  async fetch(request,env) {
    const path=new URL(request.url).pathname;
    if(path==='/pi/auth'||path.startsWith('/pi/auth/')){
      // Keep already-registered provider callbacks alive during the transition.
      if(path==='/pi/auth/connections/oauth/callback'||/^\/pi\/auth\/connections\/callback\/coneale-admin-[a-z][a-z0-9-]{1,31}$/.test(path))return handle(request);
      if(request.method==='GET')return new Response(null,{status:303,headers:{location:APP_ORIGIN+path+new URL(request.url).search,'cache-control':'no-store'}});
      return error(410);
    }
    return env.ASSETS.fetch(request);
  }
};
