import { randomBytes } from 'node:crypto';

export function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

// Design tokens from the repository's canonical DESIGN.md. Authentication
// never loads third-party fonts, scripts, imagery, analytics or CSS.
const CSS = `
.approval-payload{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;max-height:65vh;overflow:auto;color:var(--white);background:var(--raised);padding:12px;border-radius:8px}
:root{color-scheme:dark;--canvas:#000000;--card:#212121;--raised:#292929;--floating:#333333;--white:#ffffff;--muted:#999999;--border:rgba(229,231,235,.15);--accent:#0075ff;--font:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
*{box-sizing:border-box}html{min-height:100%;background:var(--canvas)}body{margin:0;color:var(--muted);font:400 14px/1.5 var(--font);letter-spacing:-.14px}main{max-width:520px;margin:0 auto;padding:40px 24px 32px}.brand{display:flex;gap:12px;align-items:center;color:var(--white);font-size:20px;font-weight:500;margin-bottom:32px}.mark{display:grid;place-items:center;width:32px;height:32px;border:1px solid var(--border);border-radius:10px;font-size:18px}.eyebrow{font-size:12px;text-transform:uppercase;letter-spacing:.08em;margin:0 0 12px}h1{font-size:40px;line-height:1.15;letter-spacing:-1.9px;font-weight:700;color:var(--white);margin:0 0 16px;overflow-wrap:anywhere}h1 span{display:block;color:var(--muted)}p{margin:0 0 16px}h2{font-size:20px;font-weight:500;line-height:1.33;color:var(--white);margin:0 0 12px}.panel{border:1px solid var(--border);border-radius:16px;background:var(--card);padding:20px;margin-top:24px}form{margin:0}label{display:block;color:var(--white);font-weight:500;margin:0 0 8px}input,select,button{font:inherit;letter-spacing:inherit}input,select{width:100%;min-width:0;min-height:48px;padding:12px;border:1px solid var(--border);border-radius:7px;background:var(--raised);color:var(--white);font-size:16px}input::placeholder{color:var(--muted)}.field{margin-bottom:16px}.hint{font-size:12px;margin:8px 0 0}button{min-height:44px;border:0;border-radius:7px;padding:12px 16px;font-weight:500;cursor:pointer;color:var(--white);background:var(--raised);width:100%}button.primary{background:var(--accent)}button.secondary{background:var(--raised);border:1px solid var(--border)}button:disabled{opacity:.65;cursor:wait}button:hover:not(:disabled){filter:brightness(1.1)}:focus-visible{outline:2px solid var(--accent);outline-offset:3px}.actions{display:grid;gap:8px;margin-top:20px}.permissions{list-style:none;padding:0;margin:0}.permissions li{display:grid;gap:4px;padding:12px 0;border-bottom:1px solid var(--border)}.permissions li:last-child{border-bottom:0}.permissions strong{font-weight:500;color:var(--white)}.permissions code{font:400 12px/1.5 var(--font);overflow-wrap:anywhere}.notice{padding:12px;border:1px solid var(--border);border-radius:10px;margin:16px 0;background:var(--raised)}footer{margin-top:24px;font-size:12px;overflow-wrap:anywhere}.error{border-left:3px solid var(--white);padding:8px 12px;background:var(--raised);margin:0 0 16px;color:var(--white)}a{color:var(--white);text-underline-offset:3px}.status{min-height:20px;margin:8px 0 0;font-size:12px}[hidden]{display:none!important}@media(min-width:640px){main{padding-top:64px}}@media(max-width:360px){main{padding:24px 16px}h1{font-size:32px;letter-spacing:-1.2px}.panel{padding:16px}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important}}
`;
const SCRIPT = `
const form=document.querySelector('form[data-login]');
if(form){
 const method=form.querySelector('[name=method]'),email=form.querySelector('[name=email]'),cred=form.querySelector('[name=credential]'),label=document.getElementById('credential-label'),emailField=document.getElementById('email-field');
 function sync(clear){const totp=method.value==='totp';emailField.hidden=totp;email.required=!totp;cred.type=totp?'text':'password';cred.inputMode=totp?'numeric':'text';cred.autocomplete=totp?'one-time-code':'current-password';cred.maxLength=totp?6:1024;cred.placeholder=totp?'6-digit code':'Password';label.textContent=totp?'Authenticator code':'Password';if(totp)cred.pattern='[0-9]{6}';else cred.removeAttribute('pattern');if(clear)cred.value='';}
 method.addEventListener('change',()=>sync(true));sync(false);
}
for(const f of document.querySelectorAll('form'))f.addEventListener('submit',()=>{const b=f.querySelector('button[type=submit]');if(b){b.disabled=true;b.textContent=b.dataset.pending||'Continuing…';}const status=document.getElementById('status');if(status)status.textContent='Processing your request…';});
`;
const LABELS = {
 'beeper:read':['Read connected messages','Read data made available by the Beeper integration.'],
 'box:execute':['Run Box tasks','Request execution in the connected Box.'],
 'box:read':['Read Box status','Inspect the connected Box.'],
 'context:read':['Read shared memory','Retrieve authorized shared context.'],
 'context:write':['Update shared memory','Store or modify shared context.'],
 'deploy:execute':['Deploy software','Request deployments on registered devices.'],
 'files:read':['Read device files','Retrieve authorized files.'],
 'files:write':['Modify device files','Request file creation and changes.'],
 'nodes:read':['View devices','List registered devices and inspect their status.'],
 'services:manage':['Manage services','Request changes to device services.'],
 'sessions:read':['Read conversations','Retrieve authorized Hermes conversation history.'],
 'terminal:execute':['Execute commands','Request terminal operations on registered devices.'],
 'openid':['Verify identity','Identify the signed-in owner.'],
 'offline_access':['Maintain access','Allow renewal of access without signing in every time.'],
};
export function loginBody(uid, error='') {
  return `<div class="panel">${error ? '<p class="error" role="alert">'+escapeHtml(error)+'</p>' : ''}<form data-login method="post" action="/pi/auth/interaction/${encodeURIComponent(uid)}/login"><input type="hidden" name="csrf" value="{{CSRF}}"><div class="field"><label for="method">Sign-in method</label><select id="method" name="method"><option value="totp">Authenticator code</option><option value="password">Email and password</option></select></div><div class="field" id="email-field"><label for="email">Email</label><input id="email" name="email" type="email" autocomplete="username" placeholder="Owner email"></div><div class="field"><label id="credential-label" for="credential">Password or authenticator code</label><input id="credential" name="credential" type="password" autocomplete="current-password" required maxlength="1024"></div><button class="primary" type="submit" data-pending="Signing in…">Continue</button><p id="status" class="status" role="status"></p></form></div><footer>Private owner access · Credentials stay with Hermes.</footer>`;
}
export function consentBody(uid, client, scopes) {
  const items=scopes.map(scope=>{const [title,desc]=LABELS[scope]||[scope,''];return `<li><strong>${escapeHtml(title)}</strong><span>${escapeHtml(desc)}</span><code>${escapeHtml(scope)}</code></li>`;}).join('');
  const action='/pi/auth/interaction/'+encodeURIComponent(uid);
  return `<p><strong class="client">${escapeHtml(client)}</strong> requests the following permissions.</p><div class="panel"><h2>Requested permissions</h2><ul class="permissions">${items}</ul><div class="notice">Sensitive device operations remain subject to Hermes approval rules. Authorized access may be renewed until it expires or is revoked. Manage client authorizations from the owner session manager.</div><div class="actions"><form method="post" action="${action}/consent"><input type="hidden" name="csrf" value="{{CSRF}}"><div class="field"><label for="duration">Access validity</label><select id="duration" name="duration"><option value="3600">1 hour</option><option value="86400">1 day</option><option value="604800">7 days</option><option value="2592000">30 days</option><option value="7776000" selected>90 days</option></select></div><button class="primary" type="submit" data-pending="Authorizing…">Allow access</button></form><form method="post" action="${action}/deny"><input type="hidden" name="csrf" value="{{CSRF}}"><button class="secondary" type="submit" data-pending="Cancelling…">Cancel</button></form></div><p id="status" class="status" role="status"></p></div><footer>After approval, you will return to the requesting application.</footer>`;
}
export function renderInteraction({title,subtitle,body,csrf=''}) {
  const nonce=randomBytes(18).toString('base64');
  const policy=`default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}'; form-action 'self' https://chatgpt.com; base-uri 'none'; frame-ancestors 'none'`;
  return {policy,html:`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="dark"><title>${escapeHtml(title)} · Hermes</title><style nonce="${nonce}">${CSS}</style></head><body><main><div class="brand"><span class="mark" aria-hidden="true">H</span>Hermes</div><p class="eyebrow">Private identity</p><h1>${escapeHtml(title)}${subtitle?'<span>'+escapeHtml(subtitle)+'</span>':''}</h1>${body.replaceAll('{{CSRF}}',escapeHtml(csrf))}</main><script nonce="${nonce}">${SCRIPT}</script></body></html>`};
}
