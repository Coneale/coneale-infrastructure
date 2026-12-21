import {escapeHtml as e} from './interaction-ui.js';
const time=value=>typeof value==='number'&&Number.isFinite(value)?new Date(value*1000).toISOString():'Not established';
export function managedNodePanel(node){
 const m=node?.managed_lifecycle;if(!m||m.provider!=='lightning')return '';
 const labels={UNKNOWN:'Not yet verified',STOPPED:'Sleeping',STARTING:'Starting',SSH_INITIALIZING:'Preparing connection',READY:'Ready',BUSY:'Working',DRAINING:'Finishing work',STOPPING:'Stopping',ERROR:'Needs attention',BILLING_BLOCKED:'Free eligibility required'};
 const explanation=m.reason==='account_free_admission_contract_unverified'?'This account’s free CPU allowance has not been verified. Automatic starts are blocked.':m.reason==='free_eligibility_unknown'?'Free eligibility could not be confirmed. No start was authorized.':m.reason?.replaceAll('_',' ');
 const remaining=typeof m.remaining_seconds==='number'?Math.floor(m.remaining_seconds/60)+' minutes':'Unknown — no execution permitted';
 const history=(m.events||[]).slice(0,12).map(x=>'<li>'+e(time(x.at))+' · '+e(x.event)+'</li>').join('');
 return '<section class="panel"><h2>Lightning Studio · '+e(labels[m.state]||'Unknown')+'</h2><p>On-demand CPU worker, reached directly from Oracle. A sleeping Studio is available on demand only after free-session admission is verified.</p>'
 +'<dl><dt>Machine</dt><dd>'+e(m.machine_type)+' · GPU unverified</dd><dt>Billing policy</dt><dd>Free only · '+(m.billing_verified?'Verified for this tracked session':'Account eligibility not verified')+'</dd>'
 +'<dt>Remaining session</dt><dd>'+e(remaining)+'</dd><dt>Mandatory provider shutdown</dt><dd>'+e(time(m.stop_at))+'</dd><dt>Last SSH check</dt><dd>'+e(time(m.last_ssh_health))+'</dd>'
 +'<dt>Automatic wake</dt><dd>'+(m.auto_wake?'Configured; admission checks still mandatory':'Disabled')+'</dd><dt>Idle shutdown</dt><dd>'+e(Math.round(m.idle_seconds/60))+' minutes</dd>'
 +'<dt>Effective resources</dt><dd>Use cgroup-verified worker telemetry. Reported filesystem capacity is not the free persistent storage allowance.</dd></dl>'
 +(m.reason?'<p class="notice">'+e(explanation)+'</p>':'')
 +(m.owner_attention_required?'<p class="error" role="alert">Shutdown has not been confirmed. Check this Studio immediately in Lightning to prevent paid usage.</p>':'')
 +'<form method="post" action="/pi/auth/nodes"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="node_id" value="lightning-01"><label class="permission-check"><input type="checkbox" name="confirm" value="yes" required><span>Stopping interrupts active workloads. Request independent owner approval.</span></label><div class="actions"><button name="action" value="stop"'+(m.state==='STOPPED'?' disabled':'')+'>Request Studio stop</button><button type="button" disabled>Start unavailable until free admission is verified</button></div></form>'
 +'<details><summary>Lifecycle history</summary><ul>'+history+'</ul></details></section>';
}
