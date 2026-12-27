import test from 'node:test';
import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { once } from 'node:events';
import { SameBotRelay, approvalButton, parseApprovalCallback, approvalText } from '../src/same-bot-relay.js';
import { taskDigest } from '../src/approval-bridge.js';

const newTask=()=>({task_id:'task_'+'1'.repeat(24),target_node:'pi5',operation:'shell',client_id:'chatgpt-mcp',user_identity:'owner',required_scope:'terminal:execute',created_at:new Date().toISOString(),status:'approval_required',requires_approval:true,approved:false,approval_level:'critical',approval_reason:'Inspect a harmless deployment fixture.',approval_consequences:'Runs the shown command as the worker account.',payload:{command:'printf coneale-approval-fixture'}});
const key='owner-service-secret',bot='existing-primary-bot-token',owner='123',botId=456;
const callback=(task,data=approvalButton(key,task,'a'),overrides={})=>({id:'callback-id',from:{id:123,is_bot:false},message:{message_id:7,chat:{id:123,type:'private'},from:{id:botId,is_bot:true},text:approvalText(task),reply_markup:{inline_keyboard:[[{text:'✅ Approve',callback_data:approvalButton(key,task,'a')},{text:'❌ Reject',callback_data:approvalButton(key,task,'d')}]]},...overrides.message},data,...overrides});

test('single existing bot sends full task context and one expiring, exact-action button pair',async()=>{
 const task=newTask();
 const encoded=approvalButton(key,task,'a');
 assert.ok(Buffer.byteLength(encoded)<=64);
 assert.deepEqual(parseApprovalCallback(encoded),{intent:'a',task:task.task_id,expiry:Math.floor(Date.parse(task.approval_expires_at||'')/1000)||parseInt(encoded.split(':')[3],36),mac:encoded.split(':')[4]});
 assert.notEqual(approvalButton(key,task,'a'),approvalButton(key,task,'d'));
 assert.notEqual(approvalButton(key,{...task,payload:{command:'different'}},'a'),encoded);
 assert.match(approvalText(task),/Reason:/);assert.match(approvalText(task),/Risk:/);assert.match(approvalText(task),/Expected consequences:/);assert.match(approvalText(task),/Expires:/);
 assert.doesNotMatch(approvalText(task),/TOTP|authenticator|step.?up|review on web/i);
});

test('owner callback is acknowledged immediately, recorded once, and edits original message through execution completion',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-'));
 let relay,sent,task=newTask(),pending=[task],resolutionCount=0,status='approval_required';const methods=[];
 try{
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>pending,
   resolve:async(id,intent,digest)=>{
    assert.equal(methods.at(-1).method,'answerCallbackQuery','Telegram must clear spinner before API work');
    assert.equal(id,task.task_id);assert.equal(digest,taskDigest(task));resolutionCount++;
    status=intent==='approve'?'queued':'cancelled';pending=[];
    return {task_id:id,approved:intent==='approve',status};
   },status:async()=>({task_id:task.task_id,status,operation:task.operation,exit_code:0})};
  const fetcher=async(url,opts)=>{
   const method=url.split('/').at(-1),body=JSON.parse(opts.body);methods.push({method,body});
   const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?(sent=body,{message_id:7,chat:{id:123}}):method==='getUpdates'?[]:true;
   return {status:200,ok:true,json:async()=>({ok:true,result})};
  };
  relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();assert.equal(relay.isReady(),false,'bot identity alone is not polling readiness');await relay.poll({timeout:0});assert.equal(relay.isReady(),true);await relay.notify();
  assert.equal(methods.filter(x=>x.method==='sendMessage').length,1);
  assert.match(sent.text,/Exact action:/);assert.match(sent.text,/Expected consequences:/);
  assert.equal(sent.reply_markup.inline_keyboard.length,1);
  const query=callback(task);
  await relay.decision(query);assert.equal(resolutionCount,1);assert.equal(status,'queued');
  assert.equal(methods.find(x=>x.method==='editMessageText').body.message_id,7);
  assert.match(methods.find(x=>x.method==='editMessageText').body.text,/Status: Executing/);
  assert.deepEqual(methods.find(x=>x.method==='editMessageText').body.reply_markup,{inline_keyboard:[]});
  status='completed';await relay.notify();
  const completion=methods.filter(x=>x.method==='editMessageText').at(-1);
  assert.equal(completion.body.message_id,7);assert.match(completion.body.text,/Status: Successful/);
  await relay.decision(query);assert.equal(resolutionCount,1,'replayed buttons cannot repeat approval');
  const saved=JSON.parse(await readFile(join(dir,'state.json'),'utf8'));
  assert.equal(saved.records[0][1].status,'completed');
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('advanceOutcomes stops polling tasks whose terminal status has already been displayed',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-terminal-'));
 try{
  const task=newTask();let status='approval_required',statusCalls=0;
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>status==='approval_required'?[task]:[],
   resolve:async(id)=>{status='queued';return {task_id:id,approved:true,status};},
   status:async()=>{statusCalls++;return {task_id:task.task_id,status,operation:task.operation,exit_code:0};}};
  const fetcher=async(url)=>{const method=url.split('/').at(-1);
   const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?{message_id:7,chat:{id:123}}:true;
   return {status:200,ok:true,json:async()=>({ok:true,result})};};
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  assert.equal(statusCalls,1);
  await relay.decision(callback(task));
  status='completed';
  await relay.notify();
  assert.equal(statusCalls,2);
  await relay.notify();
  await relay.notify();
  assert.equal(statusCalls,2,'terminal displayed tasks must not be polled repeatedly');
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('reject edits the same message and never starts execution; duplicate callback is inert',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-reject-flow-'));
 try{
  const task=newTask();let status='approval_required',approved=false,sends=0,cancels=0;const methods=[];
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>status==='approval_required'?[task]:[],
   resolve:async(id,intent)=>{if(intent==='deny'){cancels++;status='cancelled';return {task_id:id,status,approved:false};}approved=true;return {task_id:id,status:'queued',approved:true};},
   status:async()=>({task_id:task.task_id,status,operation:task.operation})};
  const fetcher=async(url,opts)=>{const method=url.split('/').at(-1),body=JSON.parse(opts.body);methods.push({method,body});
   const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?(sends++,{message_id:7,chat:{id:123}}):true;
   return {status:200,json:async()=>({ok:true,result})};};
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  const taskMessage=callback(task,approvalButton(key,task,'d'));
  await relay.decision(taskMessage);assert.equal(cancels,1);assert.equal(approved,false);assert.equal(status,'cancelled');
  const edited=methods.filter(x=>x.method==='editMessageText').at(-1);
  assert.equal(edited.body.message_id,7);assert.match(edited.body.text,/Status: Rejected by Owner/);
  assert.deepEqual(edited.body.reply_markup,{inline_keyboard:[]});
  await relay.decision(taskMessage);assert.equal(cancels,1);
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('uncertain sendMessage is recorded durably and never duplicated after restart',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-outbox-'));
 try{
  const task=newTask(),file=join(dir,'state.json');let sends=0;
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>[task],status:async()=>({status:'approval_required'})};
  const fetcher=async(url,opts)=>{const method=url.split('/').at(-1);const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?(sends++,null):true;
   if(method==='sendMessage')throw new Error('connection dropped after request');
   return {status:200,json:async()=>({ok:true,result})};};
  let relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  assert.equal(sends,1);assert.equal(relay.sent.get(task.task_id).status,'notification_uncertain');
  const saved=JSON.parse(await readFile(file,'utf8'));assert.equal(saved.records[0][1].messageId,0);
  relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();assert.equal(sends,1);
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('owner callback safely reconciles an ambiguously delivered approval without resending',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-uncertain-callback-'));
 try{
  const task=newTask(),file=join(dir,'state.json');let sends=0,resolves=0,sent;const methods=[];
  let status='approval_required';
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>[task],
   resolve:async(id,intent,digest)=>{assert.equal(id,task.task_id);assert.equal(digest,taskDigest(task));resolves++;status='queued';return {task_id:id,approved:intent==='approve',status};},
   status:async()=>({task_id:task.task_id,status,operation:task.operation})};
  const fetcher=async(url,opts)=>{
   const method=url.split('/').at(-1),body=JSON.parse(opts.body);methods.push({method,body});
   let result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;
   if(method==='sendMessage'){sends++;sent=body;throw new Error('response lost after Telegram accepted the message');}
   if(method==='editMessageText')result={message_id:body.message_id,chat:{id:123}};
   return {status:200,json:async()=>({ok:true,result})};
  };
  const relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  assert.equal(relay.sent.get(task.task_id).status,'notification_uncertain');
  const invalid=callback(task,approvalButton('wrong-key',task,'a'));invalid.message.message_id=71;invalid.message.reply_markup=sent.reply_markup;
  await relay.decision(invalid);assert.equal(resolves,0,'a forged callback cannot recover the uncertain message');
  const query=callback(task,sent.reply_markup.inline_keyboard[0][0].callback_data);query.message.message_id=72;query.message.reply_markup=sent.reply_markup;
  await relay.decision(query);
  assert.equal(resolves,1);assert.equal(sends,1,'uncertain send is never repeated');
  assert.equal(relay.sent.get(task.task_id).messageId,72);
  assert.equal(methods.filter(x=>x.method==='editMessageText').at(-1).body.message_id,72);
  await relay.decision(query);assert.equal(resolves,1,'replayed callback cannot execute twice');
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('concurrent approvals remain bound to their own task and Telegram message',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-concurrent-'));
 try{
  const first=newTask(),second={...newTask(),task_id:'task_'+'2'.repeat(24),payload:{command:'printf second'}};
  const tasks=[first,second],statuses=new Map(tasks.map(task=>[task.task_id,'approval_required'])),messageIds=new Map(),resolveCalls=[],callbackAnswers=new Map();let nextMessage=10;const methods=[];
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>tasks.filter(task=>statuses.get(task.task_id)==='approval_required'),
   resolve:async(id,intent)=>{resolveCalls.push([id,intent]);statuses.set(id,intent==='approve'?'queued':'cancelled');return {task_id:id,approved:intent==='approve',status:statuses.get(id)};},
   status:async(id)=>({task_id:id,status:statuses.get(id),operation:'shell',exit_code:0})};
  const fetcher=async(url,opts)=>{const method=url.split('/').at(-1),body=JSON.parse(opts.body);methods.push({method,body});
   let result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;
   if(method==='sendMessage'){const id=++nextMessage;messageIds.set(body.text.includes('printf second')?second.task_id:first.task_id,id);result={message_id:id,chat:{id:123}};}
   if(method==='answerCallbackQuery')callbackAnswers.set(body.callback_query_id,body.text);
   return {status:200,json:async()=>({ok:true,result})};};
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  assert.equal(methods.filter(item=>item.method==='sendMessage').length,2);
  const decisions=tasks.map((task,index)=>{const query=callback(task,approvalButton(key,task,index===0?'a':'d'));query.id='callback-'+task.task_id;query.message.message_id=messageIds.get(task.task_id);return query;});
  await Promise.all(decisions.map(query=>relay.decision(query)));
  assert.deepEqual(resolveCalls,[[first.task_id,'approve'],[second.task_id,'deny']],`first callback response: ${callbackAnswers.get('callback-'+first.task_id)}`);
  assert.equal(callbackAnswers.get('callback-'+first.task_id),'Recording your decision…');
  assert.equal(statuses.get(first.task_id),'queued');assert.equal(statuses.get(second.task_id),'cancelled');
  assert.equal(methods.filter(item=>item.method==='editMessageText').length,2);
  assert.deepEqual(new Set(methods.filter(item=>item.method==='editMessageText').map(item=>item.body.message_id)),new Set(messageIds.values()));
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('expired approval tap explains expiry before acknowledging a decision',async()=>{
 const task={...newTask(),created_at:new Date(Date.now()-16*60*1000).toISOString()};
 const expiredAt=Math.floor(Date.parse(task.created_at)/1000)+15*60;
 const methods=[];let pendingCalls=0,resolves=0;
 const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',
  pending:async()=>{pendingCalls++;return [];},resolve:async()=>{resolves++;},status:async()=>({status:'expired'})};
 const fetcher=async(url,opts)=>{
  const method=url.split('/').at(-1),body=JSON.parse(opts.body);methods.push({method,body});
  const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;
  return {status:200,json:async()=>({ok:true,result})};
 };
 const relay=new SameBotRelay({bridge,stateFile:'/tmp/unused-approval-test-state',fetcher});
 relay.botId=botId;
 const query=callback(task,approvalButton(key,task,'a',expiredAt));
 await relay.decision(query);
 const answer=methods.find(item=>item.method==='answerCallbackQuery')?.body;
 assert.equal(answer?.show_alert,true);
 assert.match(answer?.text||'',/expired.*nothing was executed/i);
 assert.equal(pendingCalls,0);assert.equal(resolves,0);
});

test('unauthorized accounts, groups, forged action, edited message and expired buttons never resolve',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-reject-'));
 try{
  const task=newTask();let calls=0;const methods=[];
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>[task],resolve:async()=>{calls++;return {task_id:task.task_id,approved:true,status:'queued'};},status:async()=>({status:'approval_required'})};
  const fetcher=async(url,opts)=>{const method=url.split('/').at(-1);methods.push(method);const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;return {status:200,json:async()=>({ok:true,result})};};
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  const base=callback(task);
  await relay.decision({...base,from:{id:124,is_bot:false}});
  await relay.decision({...base,message:{...base.message,chat:{id:123,type:'group'}}});
  await relay.decision({...base,message:{...base.message,text:'tampered'}});
  await relay.decision({...base,data:approvalButton('wrong-key',task,'a')});
  const expiredData=approvalButton(key,task,'a',Math.floor(Date.now()/1000)-1);
  await relay.decision({...base,data:expiredData});
  assert.equal(calls,0);assert.ok(methods.filter(m=>m==='answerCallbackQuery').length>=5);
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('restart migrates an existing bot message in place and does not send a duplicate',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-migrate-'));
 try{
  const task=newTask();let sends=0,edits=0;const file=join(dir,'state.json');
  const oldKeyTag=(await import('node:crypto')).createHmac('sha256',key).update('same-bot-state-v1').digest('hex');
  const oldTaskDigest=taskDigest(task);
  await (await import('node:fs/promises')).writeFile(file,JSON.stringify({keyTag:oldKeyTag,records:[[task.task_id,{messageId:42,digest:oldTaskDigest}]]}),{mode:0o600});
  const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>[task],status:async()=>({status:'approval_required'})};
  const fetcher=async(url,opts)=>{const method=url.split('/').at(-1);const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?(sends++,{message_id:43,chat:{id:123}}):method==='editMessageText'?(edits++,{message_id:42,chat:{id:123}}):true;return {status:200,json:async()=>({ok:true,result})};};
  const relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();
  assert.equal(sends,0);assert.equal(edits,1);assert.equal(relay.sent.get(task.task_id).messageId,42);
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('maintenance failure includes safe phase and rollback but omits raw output',()=>{
 const task={...newTask(),operation:'owner_maintenance',target_node:'oracle',failure_category:'maintenance',
  exit_code:1,deployment_phase:'readiness',rollback:'verified',stdout:'private fixture output'};
 const message=approvalText(task,'failed');
 for(const label of [task.task_id,'oracle','Phase: readiness','Exit code: 1','Previous release restored'])assert.ok(message.includes(label));
 assert.doesNotMatch(message,/private fixture output/);
});

test('gateway disconnect cancels its Telegram long poll and concurrent requests never masquerade as Telegram 409',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-poll-drain-'));
 let resolveStarted,resolveAborted,calls=0;
 const started=new Promise(resolve=>{resolveStarted=resolve;});
 const aborted=new Promise(resolve=>{resolveAborted=resolve;});
 const bridge={token:key,botToken:bot,chatId:owner,pending:async()=>[],status:async()=>({})};
 const fetcher=async(_url,opts)=>{
  calls++;
  if(calls===1)return await new Promise((_resolve,reject)=>{
   resolveStarted();
   opts.signal.addEventListener('abort',()=>{resolveAborted();const error=new Error('aborted');error.name='AbortError';reject(error);},{once:true});
  });
  return {status:200,json:async()=>({ok:true,result:[]})};
 };
 const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});relay.botId=botId;
 const server=relay.server();server.listen(0,'127.0.0.1');await once(server,'listening');
 const origin=`http://127.0.0.1:${server.address().port}`;
 const poll=signal=>fetch(origin+'/getUpdates',{method:'POST',headers:{Authorization:`Bearer ${bot}`,'Content-Type':'application/json'},body:JSON.stringify({timeout:0,allowed_updates:['message']}),signal});
 try{
  const controller=new AbortController();
  const first=poll(controller.signal).catch(error=>error.name);
  await started;
  const overlap=await poll();
  assert.equal(overlap.status,503);
  assert.doesNotMatch(await overlap.text(),/Another poll is active/);
  controller.abort();
  assert.equal(await first,'AbortError');
  await aborted;
  for(let attempt=0;relay.polling&&attempt<20;attempt++)await new Promise(resolve=>setTimeout(resolve,5));
  assert.equal(relay.polling,false);
  const recovered=await poll();
  assert.equal(recovered.status,200);
  assert.equal((await recovered.json()).ok,true);
  assert.equal(calls,2,'the aborted upstream long poll is cancelled and one replacement poll is made');
 }finally{
  server.close();await once(server,'close');await rm(dir,{recursive:true,force:true});
 }
});

test('ambiguous Telegram delivery logs only a sanitized transport category and never retries the message',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-send-diagnostic-'));
 const task=newTask();let sends=0,logged='';
 const bridge={token:key,botToken:bot,chatId:owner,pending:async()=>[task],status:async()=>({})};
 const fetcher=async(url,opts)=>{
  const method=url.split('/').at(-1);
  if(method==='sendMessage'){
   sends++;
   const error=new Error('raw body contains sensitive message text and credential');error.cause={code:'ETIMEDOUT'};throw error;
  }
  const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;
  return {status:200,json:async()=>({ok:true,result})};
 };
 const original=console.warn;
 try{
  console.warn=value=>{logged+=String(value);};
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});await relay.init();relay.lastPoll=Date.now();await relay.notify();await relay.notify();
  const record=relay.sent.get(task.task_id);
  assert.equal(sends,1,'an ambiguous Telegram send must not be repeated');
  assert.equal(record.status,'notification_uncertain');
  assert.match(logged,/"failure_category":"transport_etimedout"/);
  assert.doesNotMatch(logged,/raw body|sensitive message text|credential|existing-primary-bot-token/);
 }finally{console.warn=original;await rm(dir,{recursive:true,force:true});}
});

test('prunes expired and completed entries when sent map reaches 200 capacity',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-approval-capacity-'));
 const freshTask=newTask();
 const stateRecords=[];
 for(let i=0;i<200;i++){
  stateRecords.push([
   'task_'+String(i).padStart(24,'0'),
   {messageId:i+1,digest:'d'+i,expiresAt:100,version:2,status:'completed',displayedStatus:'completed'}
  ]);
 }
 await writeFile(join(dir,'state.json'),JSON.stringify({
  keyTag:createHmac('sha256',key).update('same-bot-state-v2').digest('hex'),
  records:stateRecords
 }));
 let sends=0;
 const bridge={token:key,botToken:bot,chatId:owner,pending:async()=>[freshTask],status:async()=>({})};
 const fetcher=async(url,opts)=>{
  const method=url.split('/').at(-1);
  if(method==='sendMessage'){sends++;return {status:200,json:async()=>({ok:true,result:{message_id:999,chat:{id:123}}})};}
  const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:true;
  return {status:200,json:async()=>({ok:true,result})};
 };
 try{
  const relay=new SameBotRelay({bridge,stateFile:join(dir,'state.json'),fetcher});
  await relay.init();relay.lastPoll=Date.now();
  await relay.notify();
  assert.equal(sends,1,'new pending approval must still be sent after pruning capacity state');
  assert.ok(relay.sent.has(freshTask.task_id));
 }finally{await rm(dir,{recursive:true,force:true});}
});

test('provider shutdown warning uses the existing bot and is deduplicated across restart',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'coneale-provider-alert-'));try{
 const file=join(dir,'state.json');let sends=0;
 const bridge={token:key,botToken:bot,chatId:owner,origin:'https://example.test',pending:async()=>[],providerAlerts:async()=>[{id:'lightning-'+'a'.repeat(20),message:'Studio shutdown unconfirmed. Check the provider.'}]};
 const fetcher=async(url,opts)=>{const method=url.split('/').at(-1);const result=method==='getMe'?{id:botId,is_bot:true}:method==='getWebhookInfo'?{url:''}:method==='getChat'?{id:123,type:'private'}:method==='sendMessage'?(sends++,{message_id:7}):[];return {status:200,json:async()=>({ok:true,result})};};
 let relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();await relay.notify();assert.equal(sends,1);
 relay=new SameBotRelay({bridge,stateFile:file,fetcher});await relay.init();await relay.poll({timeout:0});await relay.notify();assert.equal(sends,1);
 }finally{await rm(dir,{recursive:true,force:true});}
});
