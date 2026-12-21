import test from 'node:test';import assert from 'node:assert/strict';import {managedNodePanel} from '../src/managed-node-ui.js';
test('sleeping provider panel never invents free eligibility, GPU, storage or successful execution',()=>{
 const html=managedNodePanel({managed_lifecycle:{provider:'lightning',state:'STOPPED',machine_type:'cpu-4',idle_seconds:600,auto_wake:false,events:[]}});
 assert.match(html,/Account eligibility not verified/);assert.match(html,/GPU unverified/);assert.match(html,/not the free persistent storage allowance/);assert.match(html,/Start unavailable/);assert.match(html,/name="csrf"/);assert.match(html,/Stopping interrupts/);
});
test('billing failure is actionable and event content escaped',()=>{
 const html=managedNodePanel({managed_lifecycle:{provider:'lightning',state:'ERROR',machine_type:'cpu-4',idle_seconds:600,owner_attention_required:true,events:[{at:0,event:'<unsafe>'}]}});
 assert.match(html,/role="alert"/);assert.match(html,/&lt;unsafe&gt;/);assert.doesNotMatch(html,/<unsafe>/);
});
