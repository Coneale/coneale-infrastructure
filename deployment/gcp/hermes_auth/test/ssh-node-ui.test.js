import test from 'node:test';
import assert from 'node:assert/strict';
import {sshNodePanel} from '../src/ssh-node-ui.js';
test('SSH-only panel renders policies and confirmation without claiming enrollment',()=>{
 const html=sshNodePanel({ssh_nodes:[{target:'box',label:'<owned>',health:'unverified',policy:'read_only',enabled:false}]},{devices:[{target:'box',host:'192.0.2.1'}]});
 assert.match(html,/SSH only/);assert.match(html,/&lt;owned&gt;/);assert.match(html,/name="confirm_target"/);assert.match(html,/ssh-configure/);assert.match(html,/ssh-remove/);assert.match(html,/do not receive automatic task placement/);
 assert.doesNotMatch(html,/identity_file|BEGIN.*PRIVATE KEY/);
});
test('Unavailable inventory has an explicit failure state',()=>assert.match(sshNodePanel(null,null),/inventory unavailable/));
