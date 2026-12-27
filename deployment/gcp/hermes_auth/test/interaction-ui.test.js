import { runInNewContext } from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderInteraction, loginBody } from '../src/interaction-ui.js';
import { PORTFOLIO_REDIRECT, PORTFOLIO_AGENT_REDIRECT } from '../src/policy.js';

test('interaction CSP allows only the fixed callback for the requesting portfolio client',()=>{
  const policy=clientId=>renderInteraction({title:'Consent',body:'',clientId}).policy;
  assert.ok(policy('portfolio-admin').includes("form-action 'self' "+PORTFOLIO_REDIRECT+";"));
  assert.ok(policy('portfolio-agent').includes("form-action 'self' "+PORTFOLIO_AGENT_REDIRECT+";"));
  assert.ok(policy('portfolio-admin').includes("default-src 'none'"));
  assert.ok(!policy('portfolio-admin').includes('https://chatgpt.com'));
  assert.ok(!policy('portfolio-admin').includes(PORTFOLIO_AGENT_REDIRECT));
  assert.ok(!policy('portfolio-agent').includes(PORTFOLIO_REDIRECT));
  assert.ok(policy('https://evil.invalid').includes("form-action 'self' https://chatgpt.com;"));
  assert.ok(!policy('https://evil.invalid').includes('evil.invalid'));
});

test('login motion layout keeps nonce-only CSP and escaped CSRF',()=>{
  const body='<div class="panel"><form data-login method="post" action="/pi/auth/sessions/login"><input name="csrf" value="{{CSRF}}"></form></div>';
  const {html,policy}=renderInteraction({title:'Manage sessions',subtitle:'Verify your identity.',body,csrf:'<unsafe>'});
  assert.ok(html.includes('<main class="login-layout">'));
  assert.ok(html.includes('value="&lt;unsafe&gt;"'));
  assert.ok(html.includes('prefers-reduced-motion:reduce'));
  assert.ok(html.includes('aria-busy'));
  assert.ok(policy.includes("default-src 'none'"));
  assert.ok(!policy.includes('unsafe-inline'));
  assert.ok(!renderInteraction({title:'Consent',body:'<p>Consent</p>'}).html.includes('<main class="login-layout">'));
});

test('login uses native radio methods with unchanged submitted values',()=>{
  const html=loginBody('fixture');
  assert.match(html,/type="radio" name="method" value="totp" checked/);
  assert.match(html,/type="radio" name="method" value="password"/);
  assert.match(html,/action="\/pi\/auth\/interaction\/fixture\/login"/);
});

test('admin navigation reveals deep links and busy feedback preserves the submitted operation',()=>{
  const {html}=renderInteraction({title:'Integrations',body:'<nav aria-label="Administration"></nav>'});
  const script=html.match(/<script nonce="[^"]+">([\s\S]+?)<\/script>/)[1];
  function element(props={}){
    const attributes=new Map();
    return {...props,attributes,
      setAttribute:(key,value)=>attributes.set(key,value),
      removeAttribute:key=>attributes.delete(key),
      hasAttribute:key=>attributes.has(key)};
  }
  const location=new URL('https://example.test/pi/auth/connections?tab=1#skills');
  const links=['/pi/auth/connections','/pi/auth/connections#skills'].map(href=>element({href}));
  const group={open:false};
  const events={};
  const listen=(name,handler)=>{events[name]=handler;};
  const form=element({addEventListener:listen});
  const document={
    querySelector:selector=>selector.startsWith('nav')?{querySelectorAll:()=>links}:null,
    querySelectorAll:selector=>selector==='form'?[form]:[],
    getElementById:id=>{
      assert.equal(id,'skills');
      return {closest:()=>group,scrollIntoView:()=>assert.ok(group.open)};
    },
  };
  runInNewContext(script,{window:{addEventListener:listen},document,location,URL});
  assert.equal(links[1].attributes.get('aria-current'),'location');
  location.hash='';
  events.hashchange();
  assert.equal(links[0].attributes.get('aria-current'),'page');
  assert.ok(!links[1].hasAttribute('aria-current'));

  for(const path of ['/pi/auth/skills','/pi/auth/connections?view=skills']){
    location.href=new URL(path,location).href;
    events.hashchange();
    assert.equal(links[1].attributes.get('aria-current'),'page');
    assert.ok(!links[0].hasAttribute('aria-current'));
  }

  const submitter=element({name:'operation',value:'discover',textContent:'Discover tools',disabled:false});
  events.submit({submitter});
  assert.equal(submitter.textContent,'Discovering tools…');
  assert.equal(submitter.disabled,false);
  assert.equal(submitter.value,'discover');
  let prevented=false;
  events.submit({submitter,preventDefault:()=>{prevented=true;}});
  assert.ok(prevented);
  events.pageshow({persisted:true});
  assert.equal(submitter.textContent,'Discover tools');
  assert.ok(!form.hasAttribute('aria-busy'));
  assert.ok(!submitter.hasAttribute('aria-busy'));
});
