import { createHash } from 'node:crypto';
const TASK = /^task_[a-f0-9]{24}$/;
export const APPROVAL_TTL_MS = 15 * 60 * 1000;
export const validTask = id => typeof id === 'string' && TASK.test(id);
export const validIntent = value => ['approve','deny'].includes(value);
export function taskDigest(task) {
  return createHash('sha256').update(JSON.stringify([
    task.task_id,task.target_node,task.operation,task.payload,task.client_id,
    task.user_identity,task.required_scope,task.approval_reason,
    task.approval_consequences,task.created_at,
  ])).digest('hex');
}
export function approvalExpiry(task) {
  const supplied=Date.parse(task?.approval_expires_at || '');
  if(Number.isFinite(supplied))return Math.floor(supplied/1000);
  const created=Date.parse(task?.created_at || '');
  return Number.isFinite(created)?Math.floor((created+APPROVAL_TTL_MS)/1000):0;
}
export function approvalPath(id, intent) {
  if (!validTask(id) || !validIntent(intent)) throw new Error('Invalid approval selection');
  return '/pi/auth/approvals?task='+id+'&intent='+intent;
}
export class ApprovalBridge {
  constructor({token,botToken,chatId,origin,apiBase='http://127.0.0.1:8000',fetcher=fetch}) {
    if (!token || !origin) throw new Error('Missing approval configuration');
    this.token=token; this.botToken=botToken; this.chatId=chatId; this.origin=origin;
    this.apiBase=apiBase; this.fetcher=fetcher;
  }
  async api(path,method='GET') {
    const response=await this.fetcher(this.apiBase+'/v1/tasks'+path,{method,headers:{Authorization:'Bearer '+this.token},redirect:'error',signal:AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error('Approval API HTTP '+response.status);
    return response.json();
  }
  async providerAlerts(){const data=await this.api('/provider-alerts');return Array.isArray(data.alerts)?data.alerts:[];}
  async pending() {
    const data=await this.api('/pending-approval?limit=200');
    if (!Array.isArray(data.tasks)) throw new Error('Invalid pending list');
    return data.tasks.filter(t=>validTask(t.task_id)&&t.status==='approval_required'&&t.requires_approval===true&&!t.approved);
  }
  async resolve(id,intent,digest) {
    if (!validTask(id)||!validIntent(intent)||typeof digest!=='string') throw new Error('Invalid approval request');
    const task=(await this.pending()).find(t=>t.task_id===id);
    if (!task||taskDigest(task)!==digest) throw new Error('Task changed or no longer pending');
    if(approvalExpiry(task)<=Math.floor(Date.now()/1000))throw new Error('Approval expired');
    // Decisions come only from a separately authenticated owner portal or the
    // private Telegram callback relay. The requesting agent cannot call this
    // path using its external-brain identity.
    return this.api('/'+id+'/'+(intent==='approve'?'approve':'cancel'),'POST');
  }
  async status(id) {
    if(!validTask(id))throw new Error('Invalid task');
    return this.api('/'+id+'/approval-status');
  }
}
