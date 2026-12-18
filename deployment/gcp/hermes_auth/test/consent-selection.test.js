import test from 'node:test';
import assert from 'node:assert/strict';
import { runInNewContext } from 'node:vm';
import {selectedConsentScopes, PUBLIC_SCOPES} from '../src/policy.js';
import {consentBody, renderInteraction} from '../src/interaction-ui.js';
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
test('consent screen restores select all, deselect all, indeterminate state, live count, and 90-day default',()=>{
 const requested=['openid',...PUBLIC_SCOPES];
 const body=consentBody('fixture','ChatGPT',requested,{clientId:'https://chatgpt.com/oauth/client.json',implicitRefresh:true});
 assert.match(body,/data-consent-action="select-all"/);
 assert.match(body,/data-consent-action="deselect-all"/);
 assert.match(body,/data-consent-select-all/);
 assert.match(body,/<option value="7776000" selected>90 days<\/option>/);
 assert.doesNotMatch(body,/nodes:admin|tasks:approve/);
 const {html}=renderInteraction({title:'Authorize access',subtitle:'Stay in control.',body,csrf:'tok'});
 assert.ok(html.includes('data-theme-toggle'));
 assert.ok(html.includes('prefers-color-scheme:light'));
 const script=html.match(/<script nonce="[^"]+">([\s\S]+?)<\/script>/)[1];
 const makeEl=(extra={})=>{
  const listeners={};const attrs=new Map();
  return {attributes:attrs,
   addEventListener:(n,fn)=>{(listeners[n]??=[]).push(fn);},
   dispatch:(n,ev={})=>{for(const fn of listeners[n]||[])fn(ev);},
   setAttribute:(k,v)=>attrs.set(k,v),removeAttribute:k=>attrs.delete(k),hasAttribute:k=>attrs.has(k),
   closest:()=>null,querySelector:()=>null,...extra};
 };
 const boxes=PUBLIC_SCOPES.map(s=>makeEl({name:'allow:'+s,checked:false}));
 const master=makeEl({checked:false,indeterminate:false});
 const count=makeEl({dataset:{requiredCount:'1'},textContent:''});
 const selectBtn=makeEl();const deselectBtn=makeEl();
 const form=makeEl({querySelectorAll:s=>s.includes('allow:')?boxes:[],querySelector:s=>s==='[data-consent-select-all]'?master:s==='#consent-selection-count'?count:s==='[data-consent-action="select-all"]'?selectBtn:s==='[data-consent-action="deselect-all"]'?deselectBtn:null});
 const themeBtn=makeEl({textContent:''});
 runInNewContext(script,{window:{matchMedia:()=>({matches:false,addEventListener:()=>{}}),addEventListener:()=>{}},document:{documentElement:{dataset:{}},querySelector:s=>s==='[data-theme-toggle]'?themeBtn:s==='form[data-consent-form]'?form:null,querySelectorAll:()=>[],getElementById:()=>null},location:new URL('https://example.test/pi/auth/interaction/fixture'),URL});
 assert.equal(count.textContent,`0 of ${PUBLIC_SCOPES.length} optional selected · 1 required (1 of ${requested.length} active)`);
 assert.equal(master.checked,false);assert.equal(master.indeterminate,false);
 boxes[0].checked=true;boxes[0].dispatch('change');
 assert.equal(master.checked,false);assert.equal(master.indeterminate,true);assert.equal(master.attributes.get('aria-checked'),'mixed');
 assert.equal(count.textContent,`1 of ${PUBLIC_SCOPES.length} optional selected · 1 required (2 of ${requested.length} active)`);
 selectBtn.dispatch('click');
 assert.equal(boxes.every(b=>b.checked),true);assert.equal(master.checked,true);assert.equal(master.indeterminate,false);
 assert.equal(count.textContent,`${PUBLIC_SCOPES.length} of ${PUBLIC_SCOPES.length} optional selected · 1 required (${requested.length} of ${requested.length} active)`);
 deselectBtn.dispatch('click');
 assert.equal(boxes.every(b=>!b.checked),true);assert.equal(master.checked,false);assert.equal(master.indeterminate,false);
});
