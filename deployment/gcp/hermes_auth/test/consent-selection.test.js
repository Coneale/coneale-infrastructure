import test from 'node:test';
import assert from 'node:assert/strict';
import {selectedConsentScopes} from '../src/policy.js';
import {consentBody} from '../src/interaction-ui.js';
test('explicit subset only and reject forged permissions',()=>{
 const requested=['openid','nodes:read','terminal:execute'];
 assert.deepEqual(selectedConsentScopes(requested,{consent_version:'1','allow:nodes:read':'yes'}),{allowed:['openid','nodes:read'],denied:['terminal:execute']});
 assert.throws(()=>selectedConsentScopes(requested,{}));
 assert.throws(()=>selectedConsentScopes(requested,{consent_version:'1','allow:tasks:approve':'yes'}));
 assert.throws(()=>selectedConsentScopes(requested,{consent_version:'1','allow:nodes:read':['yes','yes']}));
});
test('checkboxes unchecked by default and client identity escaped',()=>{
 const html=consentBody('fixture','<client>',['nodes:read','terminal:execute'],{clientId:'<id>',implicitRefresh:true});
 assert.match(html,/name="allow:nodes:read" value="yes"\s*>/);
 assert.match(html,/name="implicit_refresh" value="yes">/);
 assert.ok(html.includes('&lt;id&gt;'));
 assert.ok(!html.includes('<client>'));
});
test('Beeper write access is independently selectable and never implied by read access',()=>{
 const requested=['beeper:read','beeper:write'];
 assert.deepEqual(selectedConsentScopes(requested,{consent_version:'1','allow:beeper:read':'yes'}),{
  allowed:['beeper:read'],denied:['beeper:write'],
 });
 assert.deepEqual(selectedConsentScopes(requested,{consent_version:'1','allow:beeper:write':'yes'}),{
  allowed:['beeper:write'],denied:['beeper:read'],
 });
});
test('integration read and write scopes remain independently owner-selected',()=>{
 const requested=['integrations:read','integrations:write'];
 const html=consentBody('fixture','client',requested);
 assert.match(html,/name="allow:integrations:read" value="yes"\s*>/);
 assert.match(html,/name="allow:integrations:write" value="yes"\s*>/);
 assert.deepEqual(selectedConsentScopes(requested,{consent_version:'1','allow:integrations:read':'yes'}),{allowed:['integrations:read'],denied:['integrations:write']});
});
