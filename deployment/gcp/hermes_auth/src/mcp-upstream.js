import { lookup } from 'node:dns/promises';
import https from 'node:https';
import { isIP } from 'node:net';

const MAX=262144;
const PROTOCOL='2025-06-18';
export function endpoint(value) {
  const u=new URL(value);
  if(u.protocol!=='https:' || u.username || u.password || u.search || u.hash || u.port || !u.hostname.includes('.') || u.hostname.endsWith('.') || isIP(u.hostname) || u.hostname.startsWith('[') || /\.(localhost|local|internal|lan|test|invalid|example|onion)$/i.test(u.hostname) || u.href.length>2048)throw Error('Only public HTTPS DNS endpoints on port 443 are supported');
  return u;
}
export function publicIPv4(ip) {
  if(isIP(ip)!==4)return false;
  const [a,b,c]=ip.split('.').map(Number);
  return !(a===0||a===10||a===127||a>=224||(a===100&&b>=64&&b<=127)||(a===169&&b===254)||(a===172&&b>=16&&b<=31)||(a===192&&(b===168||b===0||b===88))||(a===198&&(b===18||b===19||b===51&&c===100))||(a===203&&b===0&&c===113));
}
async function address(url) {
  let timer;
  const rows=await Promise.race([lookup(url.hostname,{family:4,all:true}),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('DNS timeout')),5000);})]).finally(()=>clearTimeout(timer));
  if(!rows.length||rows.some(r=>!publicIPv4(r.address)))throw Error('Non-public destination refused');
  return rows[0].address;
}
function request(url,ip,token,method,message,session,version,expected) {
  return new Promise((resolve,reject)=>{
    const body=message===undefined?undefined:JSON.stringify(message);
    const headers={accept:'application/json, text/event-stream','mcp-protocol-version':version};
    if(body!==undefined){headers['content-type']='application/json';headers['content-length']=Buffer.byteLength(body);}
    if(session)headers['mcp-session-id']=session;
    if(token)headers.authorization='Bearer '+token;
    let settled=false;
    const finish=(error,result)=>{if(settled)return;settled=true;clearTimeout(timer);error?reject(error):resolve(result)};
    const req=https.request(url,{method,headers,agent:false,family:4,autoSelectFamily:false,lookup:(_name,opts,cb)=>opts?.all?cb(null,[{address:ip,family:4}]):cb(null,ip,4)},res=>{
      const status=res.statusCode;
      const sid=res.headers['mcp-session-id'];
      if(sid!==undefined&&(typeof sid!=='string'||sid.length>256||/[^\x21-\x7e]/.test(sid))){res.destroy();return finish(Error('Invalid upstream session'));}
      if(status<200||status>=300){
        const wwwAuth = res.headers['www-authenticate'];
        res.destroy();
        const err = Error('Upstream HTTP '+status);
        err.statusCode = status;
        if (typeof wwwAuth === 'string') err.wwwAuthenticate = wwwAuth;
        return finish(err);
      }
      if(expected===undefined){res.resume();res.once('end',()=>finish(null,{session:sid}));return;}
      let bytes=0,buffer='';
      const sse=String(res.headers['content-type']||'').includes('text/event-stream');
      const check=raw=>{
        let o;try{o=JSON.parse(raw)}catch{return false;}
        if(o?.jsonrpc!=='2.0'||o.id!==expected)return false;
        if(o.error||!Object.hasOwn(o,'result')){finish(Error('Upstream RPC error'));res.destroy();return true;}
        finish(null,{result:o.result,session:sid});res.destroy();return true;
      };
      res.setEncoding('utf8');
      res.on('data',chunk=>{
        bytes+=Buffer.byteLength(chunk);
        if(bytes>MAX){finish(Error('Upstream response too large'));res.destroy();return;}
        buffer+=chunk;
        if(sse){
          let m;
          while((m=/\r?\n\r?\n/.exec(buffer))){
            const block=buffer.slice(0,m.index);buffer=buffer.slice(m.index+m[0].length);
            const data=block.split(/\r?\n/).filter(x=>x.startsWith('data:')).map(x=>x.slice(5).replace(/^ /,'')).join('\n');
            if(data&&check(data))return;
          }
        }
      });
      res.on('end',()=>{if(!sse&&check(buffer))return;finish(Error('No matching MCP response'));});
      res.on('error',()=>finish(Error('Upstream transport error')));
    });
    const timer=setTimeout(()=>{finish(Error('Upstream request timeout'));req.destroy();},7000);
    req.on('error',()=>finish(Error('Upstream connection failed')));
    req.end(body);
  });
}
export async function withMcp(raw,token,fn){
  const url=endpoint(raw),ip=await address(url);
  let session,version=PROTOCOL,id=0;
  const send=async(method,params)=>{const n=++id;const r=await request(url,ip,token,'POST',{jsonrpc:'2.0',id:n,method,params},session,version,n);session=session||r.session;return r.result;};
  try{
    const init=await send('initialize',{protocolVersion:version,capabilities:{},clientInfo:{name:'Coneale',version:'1'}});
    if(!['2024-11-05','2025-03-26','2025-06-18','2025-11-25'].includes(init.protocolVersion))throw Error('Unsupported negotiated MCP protocol');
    version=init.protocolVersion;
    await request(url,ip,token,'POST',{jsonrpc:'2.0',method:'notifications/initialized'},session,version);
    return await fn(send);
  }finally{
    if(session)await request(url,ip,token,'DELETE',undefined,session,version).catch(()=>{});
  }
}
export async function discover(send){
  const tools=[];let cursor;
  for(let i=0;i<3;i++){
    const r=await send('tools/list',cursor?{cursor}:{});
    if(!Array.isArray(r.tools)||r.tools.length+tools.length>100)throw Error('Tool inventory exceeds limit');
    for(const t of r.tools)if(typeof t.name==='string'&&/^[A-Za-z0-9_.:-]{1,128}$/.test(t.name))tools.push({name:t.name,read_only:t.annotations?.readOnlyHint===true,description:String(t.description||'').slice(0,600),inputSchema:t.inputSchema});
    cursor=r.nextCursor;if(!cursor)return tools;
    if(typeof cursor!=='string'||cursor.length>2048)throw Error('Invalid upstream cursor');
  }
  throw Error('Tool inventory pagination exceeds limit');
}
