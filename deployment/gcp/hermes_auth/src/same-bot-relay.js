// The existing Hermes bot is the sole Telegram poller. Only a verified owner
// callback from its private chat can resolve a task; models never receive the
// callback MAC or the owner approval credential.
import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { open, readFile, rename } from 'node:fs/promises';
import { dirname } from 'node:path';
import { approvalExpiry, taskDigest, validTask } from './approval-bridge.js';

const equal=(a,b)=>typeof a==='string'&&typeof b==='string'&&Buffer.byteLength(a)===Buffer.byteLength(b)&&timingSafeEqual(Buffer.from(a),Buffer.from(b));
const escaped=value=>JSON.stringify(value).replace(/[\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
const terminal=new Set(['completed','failed','cancelled','expired','rejected']);
const SAFE_TRANSPORT_CODES=new Set(['ECONNRESET','ECONNREFUSED','EHOSTUNREACH','ENETUNREACH','EAI_AGAIN','ETIMEDOUT','UND_ERR_CONNECT_TIMEOUT','UND_ERR_SOCKET']);
function notificationFailure(error){
  if(Number.isInteger(error?.responseStatus))return {failure_category:'http_rejection',http_status:error.responseStatus};
  const code=error?.code??error?.cause?.code;
  if(typeof code==='string'&&SAFE_TRANSPORT_CODES.has(code))return {failure_category:'transport_'+code.toLowerCase()};
  if(error?.name==='AbortError'||error?.name==='TimeoutError')return {failure_category:'request_timeout'};
  return {failure_category:'transport_error'};
}
const approvalText=(task,status='pending')=>{
  const date=new Date(approvalExpiry(task)*1000);
  if(!Number.isFinite(date.getTime()))throw new Error('Invalid approval expiry');
  if(status==='pending')return [
    '🧠 Coneale — Approval Required',
    'Operation: '+escaped(task.operation),
    'Target node: '+escaped(task.target_node),
    'Requested by: '+escaped({client_id:task.client_id,user:task.user_identity}),
    'Exact action: '+escaped(task.payload),
    'Reason: '+escaped(task.approval_reason||'No reason supplied by requester.'),
    'Risk: '+(task.approval_level==='routine'?'Moderate — task is bounded and read-only.':'High — this task may change system or application state.'),
    'Expected consequences: '+escaped(task.approval_consequences||'Effects depend on the exact action shown above.'),
    'Expires: '+date.toISOString(),
    'Status: Awaiting approval',
  ].join('\n');
  if(status==='executing')return ['🧠 Coneale — Operation Approved','Operation: '+escaped(task.operation),'Status: Executing','Approved by: Owner'].join('\n');
  if(status==='completed')return ['🧠 Coneale — Operation Completed','Operation: '+escaped(task.operation),'Status: Successful','Verification: '+escaped(typeof task.verification==='string'&&task.verification.length<=300?task.verification:(task.exit_code===0?'Worker reported completion (exit code 0); no separate health probe was supplied.':'Worker reported completion; no separate health probe was supplied.'))].join('\n');
  if(status==='rejected')return ['🧠 Coneale — Operation Rejected','Operation: '+escaped(task.operation),'Status: Rejected by Owner','The operation was not executed.'].join('\n');
  if(status==='expired')return ['🧠 Coneale — Approval Expired','Operation: '+escaped(task.operation),'Status: Expired','The operation was not approved and was not executed.'].join('\n');
  const failure=task.failure_category==='maintenance';
  const phase=typeof task.deployment_phase==='string'&&/^[a-z0-9-]{1,40}$/.test(task.deployment_phase)
    ? task.deployment_phase : 'Unavailable';
  const rollback={verified:'Previous release restored and health verified','not-needed':'No installation attempted',unverified:'Unverified'};
  return [
    '🧠 Coneale — Operation Failed',
    'Request: '+(validTask(task.task_id)?task.task_id:'Unavailable'),
    'Target: '+escaped(task.target_node||'Unknown'),
    'Operation: '+escaped(task.operation),
    'Category: '+(failure?'Maintenance':'Worker execution'),
    'Exit code: '+(Number.isSafeInteger(task.exit_code)?task.exit_code:'Unavailable'),
    ...(failure?['Phase: '+phase,'Rollback: '+(rollback[task.rollback]||'Unavailable')]:[]),
    failure?'Review the maintenance result before requesting another release.':'Inspect the task result and worker health before retrying.'
  ].join('\n');
};

function callbackMac(key,task,intent,expiry){
  return createHmac('sha256',key).update('coneale-approval-v2:'+intent+':'+taskDigest(task)+':'+expiry).digest().subarray(0,16).toString('base64url');
}
export function approvalButton(key,task,intent,expiry=approvalExpiry(task)){
  if(!validTask(task?.task_id)||!task.requires_approval||task.status!=='approval_required'||!['a','d'].includes(intent)||!Number.isSafeInteger(expiry)||expiry<=0)throw new Error('Invalid approval button');
  const data='ca2:'+intent+':'+task.task_id.slice(5)+':'+expiry.toString(36)+':'+callbackMac(key,task,intent,expiry);
  if(Buffer.byteLength(data,'utf8')>64)throw new Error('Telegram callback data exceeds limit');
  return data;
}
export function parseApprovalCallback(data){
  if(typeof data!=='string'||Buffer.byteLength(data,'utf8')>64)return null;
  const m=/^ca2:([ad]):([a-f0-9]{24}):([0-9a-z]{1,9}):([A-Za-z0-9_-]{22})$/.exec(data);
  if(!m)return null;
  const expiry=parseInt(m[3],36);
  return Number.isSafeInteger(expiry)&&expiry>0?{intent:m[1],task:'task_'+m[2],expiry,mac:m[4]}:null;
}
function ownerCallback(query,ownerId,botId){
  const m=query?.message;
  return typeof query?.id==='string'&&query.id.length<=128&&query.from?.is_bot===false
    &&String(query.from.id)===String(ownerId)&&m?.chat?.type==='private'
    &&String(m.chat.id)===String(ownerId)&&m.from?.is_bot===true
    &&String(m.from.id)===String(botId)&&Number.isSafeInteger(m.message_id)&&m.message_id>0;
}

export class SameBotRelay {
  constructor({bridge,stateFile,fetcher=fetch}){
    if(!bridge?.token||!bridge?.botToken||!bridge?.chatId||!stateFile)throw new Error('Missing relay configuration');
    Object.assign(this,{bridge,stateFile,fetcher});
    this.owner=String(bridge.chatId);this.botId=null;this.sent=new Map();this.providerAlerts=new Map();this.busy=false;this.polling=false;this.inFlight=new Set();this.nextAttempt=0;this.lastPoll=0;this.persistTail=Promise.resolve();
  }
  async telegram(method,body,timeout=15000,signal){
    const timeoutSignal=AbortSignal.timeout(timeout);
    const response=await this.fetcher('https://api.telegram.org/bot'+this.bridge.botToken+'/'+method,{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),redirect:'error',
      signal:signal?AbortSignal.any([signal,timeoutSignal]):timeoutSignal,
    });
    const envelope=await response.json();
    return {status:response.status,envelope};
  }
  async call(method,body={}){
    const {status,envelope}=await this.telegram(method,body);
    if(status===429)this.nextAttempt=Date.now()+1000*Math.min(3600,Math.max(15,Number(envelope.parameters?.retry_after)||60));
    if(status!==200||envelope.ok!==true){
      const error=new Error('Telegram '+method+' rejected the request');error.responseStatus=status;throw error;
    }
    return envelope.result;
  }
  async init(){
    const identity=await this.call('getMe');
    const info=await this.call('getWebhookInfo');
    const chat=await this.call('getChat',{chat_id:this.owner});
    if(identity?.is_bot!==true||!Number.isSafeInteger(identity.id)||info?.url!==''||chat?.type!=='private'||String(chat.id)!==this.owner)throw new Error('Existing polling bot not verified');
    try{
      const raw=JSON.parse(await readFile(this.stateFile,'utf8'));
      if(!raw||!Array.isArray(raw.records))throw new Error('Invalid state');
      if(raw.keyTag===this.keyTag())for(const [id,state] of (raw.providerAlerts||[]).slice(-50)){if(/^lightning-[a-f0-9]{20}$/.test(id)&&['sent','uncertain'].includes(state))this.providerAlerts.set(id,state);}
      const legacyKeyTag=createHmac('sha256',this.bridge.token).update('same-bot-state-v1').digest('hex');
      if(raw.keyTag===this.keyTag()||raw.keyTag===legacyKeyTag)for(const [id,r] of raw.records.slice(0,200)){
        if(!validTask(id)||!Number.isSafeInteger(r?.messageId)||typeof r?.digest!=='string')continue;
        const status=typeof r.status==='string'?r.status:'pending';
        this.sent.set(id,{messageId:r.messageId,digest:r.digest,expiresAt:Number.isSafeInteger(r.expiresAt)?r.expiresAt:0,
          version:Number.isSafeInteger(r.version)?r.version:1,status,
          displayedStatus:typeof r.displayedStatus==='string'?r.displayedStatus:(r.version>=2?status:'pending')});
      }
    }catch(e){if(e.code!=='ENOENT')throw e;}
    this.botId=identity.id;
  }
  keyTag(){return createHmac('sha256',this.bridge.token).update('same-bot-state-v2').digest('hex');}
  isReady(){return this.botId!==null&&Date.now()-this.lastPoll<90000;}
  canNotify(task){
    if(!this.isReady()||!validTask(task?.task_id)||task.status!=='approval_required'||!task.requires_approval||task.approved)return false;
    const expiry=approvalExpiry(task);
    if(expiry<=Math.floor(Date.now()/1000))return false;
    try{return Buffer.byteLength(approvalText(task),'utf8')<=3900&&Buffer.byteLength(JSON.stringify(task.payload),'utf8')<=2500;}catch{return false;}
  }
  async persist(){
    const snapshot=JSON.stringify({keyTag:this.keyTag(),records:[...this.sent],providerAlerts:[...this.providerAlerts].slice(-50)});
    const write=async()=>{
      const tmp=this.stateFile+'.'+randomUUID()+'.tmp';
      const file=await open(tmp,'wx',0o600);
      try{await file.writeFile(snapshot);await file.sync();}
      finally{await file.close();}
      await rename(tmp,this.stateFile);
      const dir=await open(dirname(this.stateFile),'r');
      try{await dir.sync();}finally{await dir.close();}
    };
    const pending=this.persistTail.then(write,write);
    this.persistTail=pending.catch(()=>{});
    await pending;
  }
  markup(task){return {inline_keyboard:[[
    {text:'✅ Approve',callback_data:approvalButton(this.bridge.token,task,'a')},
    {text:'❌ Reject',callback_data:approvalButton(this.bridge.token,task,'d')},
  ]]};}
  async edit(task,record,status){
    const finalText=approvalText(task,status);
    await this.call('editMessageText',{chat_id:this.owner,message_id:record.messageId,text:finalText,reply_markup:{inline_keyboard:[]},link_preview_options:{is_disabled:true}});
    record.status=status;record.displayedStatus=status;record.version=2;await this.persist();
  }
  async notify(){
    if(this.busy||!this.isReady()||Date.now()<this.nextAttempt)return;
    this.busy=true;
    try{
      const nowSec=Math.floor(Date.now()/1000);
      let pruned=false;
      for(const [id,r] of this.sent){
        if(terminal.has(r.status)||(r.expiresAt>0&&r.expiresAt<=nowSec&&r.status!=='deciding'&&r.status!=='executing')){
          if(this.sent.size>=180||r.expiresAt<=nowSec){this.sent.delete(id);pruned=true;}
        }
      }
      if(this.sent.size>=200){
        for(const [id,r] of this.sent){
          if(this.sent.size<200)break;
          if(r.status!=='deciding'&&r.status!=='executing'){this.sent.delete(id);pruned=true;}
        }
      }
      if(pruned)await this.persist();
      if(typeof this.bridge.providerAlerts==='function'){
        try{for(const alert of await this.bridge.providerAlerts()){
          if(!/^lightning-[a-f0-9]{20}$/.test(alert.id)||typeof alert.message!=='string'||alert.message.length>1000||this.providerAlerts.has(alert.id))continue;
          // Persist ambiguous-delivery state before sending; never spam on restart.
          this.providerAlerts.set(alert.id,'uncertain');await this.persist();
          try{await this.call('sendMessage',{chat_id:this.owner,text:alert.message});this.providerAlerts.set(alert.id,'sent');await this.persist();}catch{}
        }}catch{}
      }
      const tasks=await this.bridge.pending();
      let newNotices=0;
      for(const t of tasks.filter(x=>this.canNotify(x))){
        const digest=taskDigest(t),expiry=approvalExpiry(t);
        const existing=this.sent.get(t.task_id);
        if(existing){
          if(existing.version<2){
            if(expiry<=Math.floor(Date.now()/1000)){
              existing.digest=digest;existing.expiresAt=expiry;await this.edit(t,existing,'expired').catch(()=>{});
            }else{
              await this.call('editMessageText',{chat_id:this.owner,message_id:existing.messageId,text:approvalText(t),reply_markup:this.markup(t),link_preview_options:{is_disabled:true}});
              existing.digest=digest;existing.expiresAt=expiry;existing.version=2;existing.status='pending';await this.persist();
            }
            continue;
          }
          if(existing.digest!==digest){
            await this.edit(t,existing,'expired').catch(()=>{});
            continue;
          }
          continue;
        }
        if(newNotices>=5||this.sent.size>=200){
          if(this.sent.size>=200)console.warn(JSON.stringify({event:'approval_notification_state_capacity'}));
          break;
        }
        if(expiry<=Math.floor(Date.now()/1000))continue;
        newNotices++;
        // Telegram has no idempotency key for sendMessage. Persist an outbox
        // marker first; after an uncertain disconnect, never send a duplicate.
        // The owner portal remains available if delivery cannot be reconciled.
        const record={messageId:0,digest,expiresAt:expiry,version:2,status:'notification_uncertain',displayedStatus:'none'};
        this.sent.set(t.task_id,record);await this.persist();
        let message;
        try{message=await this.call('sendMessage',{chat_id:this.owner,text:approvalText(t),link_preview_options:{is_disabled:true},reply_markup:this.markup(t)});}
        catch(error){
          if(Number.isInteger(error?.responseStatus)){
            this.sent.delete(t.task_id);await this.persist();
            if(this.nextAttempt<=Date.now())this.nextAttempt=Date.now()+60000;
            console.warn(JSON.stringify({event:'approval_notification_rejected',task:t.task_id,...notificationFailure(error)}));
          }else console.warn(JSON.stringify({event:'approval_notification_uncertain',task:t.task_id,...notificationFailure(error)}));
          continue;
        }
        if(!Number.isSafeInteger(message?.message_id)||message.message_id<=0||String(message.chat?.id)!==this.owner){console.warn(JSON.stringify({event:'approval_notification_unconfirmed',task:t.task_id}));continue;}
        record.messageId=message.message_id;record.status='pending';record.displayedStatus='pending';await this.persist();
      }
      await this.advanceOutcomes();
      while(this.sent.size>=200){
        const removable=[...this.sent].find(([,r])=>terminal.has(r.status));
        if(!removable)break;this.sent.delete(removable[0]);
      }
      await this.persist();
    }finally{this.busy=false;}
  }
  validMarkup(message,task){
    const rows=message.reply_markup?.inline_keyboard;
    return Array.isArray(rows)&&rows.length===1&&rows[0]?.length===2
      &&rows[0][0]?.text==='✅ Approve'&&rows[0][0]?.callback_data===approvalButton(this.bridge.token,task,'a')
      &&rows[0][1]?.text==='❌ Reject'&&rows[0][1]?.callback_data===approvalButton(this.bridge.token,task,'d');
  }
  async answer(query,text,showAlert=false){
    if(typeof query?.id!=='string')return;
    await this.call('answerCallbackQuery',{callback_query_id:query.id,text,show_alert:showAlert}).catch(()=>{});
  }
  async decision(query){
    if(!ownerCallback(query,this.owner,this.botId)){await this.answer(query,'Only the owner can decide this request.',true);return;}
    const parsed=parseApprovalCallback(query.data);
    if(!parsed){await this.answer(query,'This approval button is invalid or obsolete.',true);return;}
    // Expiry is encoded in the signed callback itself, so explain stale taps
    // before acknowledging them as if a decision were being recorded.
    if(parsed.expiry<=Math.floor(Date.now()/1000)){
      await this.answer(query,'This approval has expired. Nothing was executed; submit a new request.',true);
      return;
    }
    if(this.inFlight.has(parsed.task)){await this.answer(query,'This decision is already being processed.');return;}
    // Remove Telegram's spinner before any network call to the control plane.
    await this.answer(query,'Recording your decision…');
    this.inFlight.add(parsed.task);
    try{
      const task=(await this.bridge.pending()).find(t=>t.task_id===parsed.task);
      const record=this.sent.get(parsed.task);
      const now=Math.floor(Date.now()/1000);
      // A sendMessage timeout is ambiguous: Telegram may have accepted the
      // message even though the response was lost. Never resend that approval.
      // If the owner presses its button, recover the original message ID only
      // after the complete signed callback and displayed message are verified.
      const recoverUncertain=record?.status==='notification_uncertain'&&record.messageId===0
        &&Number.isSafeInteger(query.message.message_id)&&query.message.message_id>0;
      let mismatch=!this.canNotify(task)?'task_not_pending':!record?'message_record_missing':
        record.status!=='pending'&&!recoverUncertain?'decision_already_started':
        !recoverUncertain&&record.messageId!==query.message.message_id?'message_id':
        record.digest!==taskDigest(task)?'task_digest':record.expiresAt!==parsed.expiry?'saved_expiry':
        parsed.expiry<=now?'callback_expired':approvalExpiry(task)!==parsed.expiry?'task_expiry':
        query.message.edit_date!==undefined?'telegram_message_edited':query.message.text!==approvalText(task)?'telegram_message_text':
        !this.validMarkup(query.message,task)?'telegram_message_buttons':'';
      if(mismatch){
        console.warn(JSON.stringify({event:'telegram_approval_callback_rejected',task:parsed.task,reason:mismatch}));
        if(record&&task&&parsed.expiry<=now)await this.edit(task,record,'expired').catch(()=>{});
        return;
      }
      const expected=Buffer.from(callbackMac(this.bridge.token,task,parsed.intent,parsed.expiry));
      const received=Buffer.from(parsed.mac);
      if(expected.length!==received.length||!timingSafeEqual(expected,received)){
        console.warn(JSON.stringify({event:'telegram_approval_callback_rejected',task:parsed.task,reason:'callback_signature'}));return;
      }
      if(recoverUncertain){
        record.messageId=query.message.message_id;
        record.status='pending';
        record.displayedStatus='pending';
      }
      record.status='deciding';await this.persist();
      const intent=parsed.intent==='a'?'approve':'deny';
      const result=await this.bridge.resolve(task.task_id,intent,taskDigest(task));
      const confirmed=result?.task_id===task.task_id&&(intent==='approve'
        ?result.approved===true&&['queued','running','completed','failed'].includes(result.status)
        :result.status==='cancelled');
      if(!confirmed)throw new Error('Decision not confirmed');
      if(intent==='deny'){
        await this.edit(task,record,'rejected');
      }else{
        record.status=terminal.has(result.status)?result.status==='completed'?'completed':result.status:'executing';
        record.version=2;await this.persist();
        await this.edit(task,record,record.status).catch(()=>{});
      }
      console.log(JSON.stringify({event:'telegram_approval_decision',task:task.task_id,intent,status:result.status}));
    }catch{
      const record=this.sent.get(parsed.task);
      if(record?.status==='deciding'){
        try{
          const status=await this.bridge.status(parsed.task);
          if(status.approved&&['queued','running'].includes(status.status)){
            record.status='executing';await this.persist();
          }else if(status.status==='expired')record.status='expired';
          else record.status='pending';
        }catch{record.status='pending';}
      }
      await this.answer(query,'Decision could not be confirmed; check the approval status.');
    }finally{this.inFlight.delete(parsed.task);}
  }
  async advanceOutcomes(){
    for(const [id,record] of this.sent){
      if(!['pending','deciding','executing','completed','failed','cancelled','expired'].includes(record.status)||!record.messageId)continue;
      if(terminal.has(record.status)){
        const targetDisplay=record.status==='cancelled'?'rejected':record.status;
        if(record.displayedStatus===targetDisplay&&record.version>=2)continue;
      }
      let status;try{status=await this.bridge.status(id);}catch{continue;}
      if(status.status==='approval_required'){
        if(record.status==='deciding'){record.status='pending';await this.persist();}
        continue;
      }
      if(status.status==='queued'||status.status==='running'){
        const task={task_id:id,operation:status.operation};
        if(record.status!=='executing'){record.status='executing';await this.persist();}
        if(record.displayedStatus!=='executing')await this.edit(task,record,'executing').catch(()=>{});
      }else if(status.status==='completed'){
        const task={task_id:id,operation:status.operation,exit_code:status.exit_code,verification:status.verification};
        if(record.displayedStatus!=='completed')await this.edit(task,record,'completed').catch(()=>{});
      }else if(status.status==='failed'){
        const task={...status,task_id:id};if(record.displayedStatus!=='failed')await this.edit(task,record,'failed').catch(()=>{});
      }else if(status.status==='expired'||status.status==='cancelled'){
        const resultStatus=status.status==='expired'?'expired':'rejected';
        const task={task_id:id,operation:status.operation};if(record.displayedStatus!==resultStatus)await this.edit(task,record,resultStatus).catch(()=>{});
      }
    }
  }
  async filterUpdates(envelope){
    if(envelope?.ok!==true||!Array.isArray(envelope.result))return envelope;
    const result=[];
    for(const update of envelope.result){
      if(typeof update?.callback_query?.data==='string'&&/^(?:ca2|ha1):/.test(update.callback_query.data)){
        if(update.callback_query.data.startsWith('ha1:'))await this.answer(update.callback_query,'This approval button has expired. Check the latest request.',true);
        else await this.decision(update.callback_query);
        if(Number.isSafeInteger(update.update_id))result.push({update_id:update.update_id});
      }else result.push(update);
    }
    return {...envelope,result};
  }
  async poll(params,signal){
    // A gateway restart can close its local HTTP request before Telegram's
    // long poll finishes. The server aborts that upstream request on client
    // disconnect; during the short drain window, return a transient 503. A
    // Telegram 409 here would falsely look like a second Telegram poller.
    if(this.polling)return {status:503,envelope:{ok:false,error_code:503,description:'Polling relay is draining; retry shortly'}};
    this.polling=true;
    try{
      const response=await this.telegram('getUpdates',params,Math.max(15000,(params.timeout||0)*1000+12000),signal);
      if(response.status===200&&response.envelope?.ok===true)this.lastPoll=Date.now();
      return {...response,envelope:await this.filterUpdates(response.envelope)};
    }finally{this.polling=false;}
  }
  // Hermes remains the one poller. Approval callbacks are removed from its
  // update stream; only safe bounded polling parameters cross this loopback.
  server(){
    const server=createServer(async(req,res)=>{
      const send=(status,data)=>{if(!res.destroyed){res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(data));}};
      try{
        if(req.method!=='POST'||req.url!=='/getUpdates'||!equal(req.headers.authorization,'Bearer '+this.bridge.botToken))return send(403,{ok:false,error_code:403,description:'Forbidden'});
        let size=0;const chunks=[];
        for await(const chunk of req){size+=chunk.length;if(size>8192)return send(413,{ok:false,error_code:413,description:'Request too large'});chunks.push(chunk);}
        const params=JSON.parse(Buffer.concat(chunks).toString('utf8'));
        if(!params||typeof params!=='object'||Array.isArray(params)||Object.keys(params).some(k=>!['offset','limit','timeout','allowed_updates'].includes(k)))return send(400,{ok:false,error_code:400,description:'Invalid poll parameters'});
        for(const [key,low,high] of [['offset',0,Number.MAX_SAFE_INTEGER],['limit',1,100],['timeout',0,50]])if(params[key]!==undefined&&(!Number.isSafeInteger(params[key])||params[key]<low||params[key]>high))return send(400,{ok:false,error_code:400,description:'Invalid poll parameters'});
        if(params.allowed_updates!==undefined&&(!Array.isArray(params.allowed_updates)||params.allowed_updates.length>64||params.allowed_updates.some(x=>typeof x!=='string'||!/^[a-z_]{1,60}$/.test(x))))return send(400,{ok:false,error_code:400,description:'Invalid update types'});
        if(Array.isArray(params.allowed_updates)&&params.allowed_updates.length&&!params.allowed_updates.includes('callback_query'))params.allowed_updates.push('callback_query');
        const controller=new AbortController();
        res.once('close',()=>{if(!res.writableEnded)controller.abort();});
        const result=await this.poll(params,controller.signal);send(result.status,result.envelope);
      }catch{send(502,{ok:false,error_code:502,description:'Telegram polling relay unavailable'});}
    });
    server.requestTimeout=75000;server.headersTimeout=10000;return server;
  }
}
export { approvalText };
