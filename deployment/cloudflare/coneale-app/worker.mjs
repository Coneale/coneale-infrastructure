// Main Coneale application. OAuth issuer/resource identifiers remain canonical.
import {handle as ownerConsole} from '../coneale-admin/worker.mjs';
import {handle as canonicalControlPlane} from '../coneale-ingress/worker.mjs';
const APP='https://ai.bchbenjamin.in';
const ORIGIN='https://coneale-origin.bchbenjamin.in';
const GET=new Set(['/health','/v1/models','/v1/capabilities','/api/capabilities','/claude/api/hello','/Claude/api/hello']);
const POST=new Set(['/v1/chat/completions','/v1/responses','/v1/audio/transcriptions']);
for(const prefix of ['/codex','/Codex']){
 for(const path of ['/v1/models','/v1/capabilities','/api/capabilities'])GET.add(prefix+path);
 for(const path of ['/v1/chat/completions','/v1/responses','/v1/audio/transcriptions'])POST.add(prefix+path);
}
for(const prefix of ['/claude','/Claude']){
 GET.add(prefix+'/v1/models');GET.add(prefix+'/v1/capabilities');POST.add(prefix+'/v1/messages');
}
function unavailable(status=404){return new Response('Capability unavailable',{status,headers:{'cache-control':'no-store','x-content-type-options':'nosniff'}});}
export async function handle(request,env={},upstreamFetch=fetch){
 const url=new URL(request.url);
 if(url.origin!==APP)return unavailable();
 if(url.pathname==='/'&&(request.method==='GET'||request.method==='HEAD'))return new Response(null,{status:303,headers:{location:'/pi/auth/overview','cache-control':'no-store'}});
 if(url.pathname==='/pi/auth'||url.pathname.startsWith('/pi/auth/'))return ownerConsole(request,upstreamFetch,APP);
 if(url.pathname==='/pi'||url.pathname.startsWith('/pi/')||url.pathname.startsWith('/.well-known/')){
   const canonical=new URL(url);canonical.hostname='relay-gcp.bchbenjamin.in';
   return canonicalControlPlane(new Request(canonical,request),upstreamFetch);
 }
 if(url.search||!((request.method==='GET'||request.method==='HEAD')&&GET.has(url.pathname)||request.method==='POST'&&POST.has(url.pathname)))return unavailable();
 if(env.GATEWAY_ENABLED!=='true'||!env.INFERENCE_ORIGIN_KEY)return unavailable(503);
 const headers=new Headers(request.headers);headers.delete('cookie');headers.delete('host');
 headers.set('X-Coneale-Inference-Origin',env.INFERENCE_ORIGIN_KEY);
 // No arbitrary origin or caller-supplied forwarding destination.
 try{
   const response=await upstreamFetch(new Request(ORIGIN+'/gateway-api'+url.pathname,{
     method:request.method,headers,body:['GET','HEAD'].includes(request.method)?undefined:request.body,
     cache:'no-store',redirect:'manual',signal:request.signal,duplex:'half',
   }));
   const out=new Headers(response.headers);out.delete('set-cookie');out.set('cache-control','no-store');
   return new Response(response.body,{status:response.status,headers:out});
 }catch{return unavailable(502);}
}
export default {fetch:(request,env)=>handle(request,env)};
