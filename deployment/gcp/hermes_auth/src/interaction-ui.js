import { randomBytes } from 'node:crypto';
import { PORTFOLIO_REDIRECT, PORTFOLIO_AGENT_REDIRECT } from './policy.js';

export function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

// Design tokens from the repository's canonical DESIGN.md. Authentication
// never loads third-party fonts, scripts, imagery, analytics or CSS.
const CSS = `
/* Gateway is a nested Settings surface, with local density and theme tokens. */
.gateway-settings{min-width:0;display:grid;gap:20px;align-content:start}
.gateway-settings nav{display:flex;flex-wrap:wrap;gap:4px;padding:0 0 12px;border-bottom:1px solid var(--border)}
.gateway-settings nav a{display:inline-flex;padding:6px 10px;border-radius:7px;color:var(--muted);text-decoration:none;font-size:13px}
.gateway-settings nav a[aria-current=page]{color:var(--white);background:var(--raised);box-shadow:inset 0 -2px var(--accent)}
.gateway-settings form{display:grid;gap:12px;max-width:760px}
.gateway-settings label{margin:0;font-weight:500}
.gateway-settings input:not([type=checkbox]),.gateway-settings select,.gateway-settings textarea{display:block;margin-top:6px;background:var(--raised);color:var(--white);font:inherit;min-height:44px;border:1px solid var(--border);padding:10px;border-radius:7px;width:100%}
.gateway-settings .panel{margin:0;padding:16px;max-width:800px}
.gateway-settings summary{cursor:pointer;color:var(--white);font-weight:500;min-height:24px}
.gateway-settings details[open]>summary{margin-bottom:20px}
.gateway-settings form+form{margin-top:20px;padding-top:16px;border-top:1px solid var(--border)}
.gateway-settings .actions{margin:0;display:flex;flex-wrap:wrap;gap:8px}.gateway-settings .actions button{width:auto;min-width:120px}
.gateway-settings .permission-check input{width:20px!important;min-height:20px!important;margin-top:0}
.gateway-settings .hint{margin:0}
.gateway-settings input:focus-visible,.gateway-settings textarea:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
@media(max-width:480px){.gateway-settings .actions button{width:100%}.gateway-settings nav a{padding:6px 8px}}

.permission-check{display:flex;align-items:flex-start;gap:12px;margin:0}.permission-check input{width:20px;min-height:20px;height:20px;flex:0 0 20px;padding:0;accent-color:var(--accent);margin-top:3px}.permission-check span{display:grid;gap:4px}.permission-check small{color:var(--muted);font-weight:400}.approval-payload{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;max-height:65vh;overflow:auto;color:var(--white);background:var(--raised);padding:12px;border-radius:8px}
:root{color-scheme:dark;--canvas:#000000;--card:#212121;--raised:#292929;--floating:#333333;--white:#ffffff;--muted:#999999;--border:rgba(229,231,235,.15);--accent:#0075ff;--font:Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
*{box-sizing:border-box}html{min-height:100%;background:var(--canvas)}body{margin:0;color:var(--muted);font:400 14px/1.5 var(--font);letter-spacing:-.14px}main{max-width:520px;margin:0 auto;padding:40px 24px 32px}.brand{display:flex;gap:12px;align-items:center;color:var(--white);font-size:20px;font-weight:500;margin-bottom:32px}.mark{display:grid;place-items:center;width:32px;height:32px;border:1px solid var(--border);border-radius:10px;font-size:18px}.eyebrow{font-size:12px;text-transform:uppercase;letter-spacing:.08em;margin:0 0 12px}h1{font-size:40px;line-height:1.15;letter-spacing:-1.9px;font-weight:700;color:var(--white);margin:0 0 16px;overflow-wrap:anywhere}h1 span{display:block;color:var(--muted)}p{margin:0 0 16px}h2{font-size:20px;font-weight:500;line-height:1.33;color:var(--white);margin:0 0 12px}.panel{border:1px solid var(--border);border-radius:16px;background:var(--card);padding:20px;margin-top:24px}form{margin:0}label{display:block;color:var(--white);font-weight:500;margin:0 0 8px}input,select,button{font:inherit;letter-spacing:inherit}input,select{width:100%;min-width:0;min-height:48px;padding:12px;border:1px solid var(--border);border-radius:7px;background:var(--raised);color:var(--white);font-size:16px}input::placeholder{color:var(--muted)}.field{margin-bottom:16px}.hint{font-size:12px;margin:8px 0 0}button{min-height:44px;border:0;border-radius:7px;padding:12px 16px;font-weight:500;cursor:pointer;color:var(--white);background:var(--raised);width:100%}button.primary{background:var(--accent)}button.secondary{background:var(--raised);border:1px solid var(--border)}button:disabled{opacity:.65;cursor:wait}button:hover:not(:disabled){filter:brightness(1.1)}:focus-visible{outline:2px solid var(--accent);outline-offset:3px}.actions{display:grid;gap:8px;margin-top:20px}.permissions{list-style:none;padding:0;margin:0}.permissions li{display:grid;gap:4px;padding:12px 0;border-bottom:1px solid var(--border)}.permissions li:last-child{border-bottom:0}.permissions strong{font-weight:500;color:var(--white)}.permissions code{font:400 12px/1.5 var(--font);overflow-wrap:anywhere}.notice{padding:12px;border:1px solid var(--border);border-radius:10px;margin:16px 0;background:var(--raised)}footer{margin-top:24px;font-size:12px;overflow-wrap:anywhere}.error{border-left:3px solid var(--white);padding:8px 12px;background:var(--raised);margin:0 0 16px;color:var(--white)}a{color:var(--white);text-underline-offset:3px}.status{min-height:20px;margin:8px 0 0;font-size:12px}[hidden]{display:none!important}@media(min-width:640px){main{padding-top:64px}}@media(max-width:360px){main{padding:24px 16px}h1{font-size:32px;letter-spacing:-1.2px}.panel{padding:16px}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important}}
/* Owner console: wider content area, responsive sidebar navigation, and metric/data grids. */
main:has(nav[aria-label="Administration"]){max-width:1280px}
.console-shell{display:grid;gap:24px;align-items:start}
@media(min-width:960px){
 .console-shell{grid-template-columns:220px minmax(0,1fr);gap:28px}
 nav[aria-label="Administration"]{flex-direction:column;align-items:stretch;border-bottom:0;border-right:1px solid var(--border);padding:4px 16px 12px 0;position:sticky;top:24px}
 nav[aria-label="Administration"] a{width:100%;justify-content:flex-start;border-radius:10px;padding:9px 12px}
}
.console-main{min-width:0;display:grid;gap:20px}
.metric-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(175px,1fr))}
.metric-card{border:1px solid var(--border);border-radius:12px;background:var(--card);padding:16px}
.metric-card .metric-label{font-size:12px;color:var(--muted);margin:0 0 6px}
.metric-card .metric-value{font-size:24px;font-weight:700;letter-spacing:-.03em;color:var(--white);margin:0}
.metric-card .metric-sub{font-size:12px;color:var(--muted);margin:6px 0 0}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:100px;font-size:12px;font-weight:500;border:1px solid var(--border);background:var(--raised);color:var(--white)}
.pill.is-ok{border-color:rgba(0,117,255,.55);background:rgba(0,117,255,.14);color:var(--white)}
.pill.is-warn{border-color:rgba(245,158,11,.45);background:rgba(245,158,11,.12);color:var(--white)}
.pill.is-err{border-color:rgba(239,68,68,.5);background:rgba(239,68,68,.14);color:var(--white)}
.pill.is-muted{color:var(--muted)}
.console-grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(290px,1fr))}
.console-card{border:1px solid var(--border);border-radius:14px;background:var(--card);padding:18px;min-width:0}
.console-card h2,.console-card h3{margin:0 0 10px;color:var(--white)}
.console-card .actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.console-card .actions button{width:auto}
.console-table-wrap{overflow-x:auto;border:1px solid var(--border);border-radius:12px;background:var(--card)}
.console-table{width:100%;border-collapse:collapse;font-size:13px;text-align:left}
.console-table th,.console-table td{padding:11px 14px;border-bottom:1px solid var(--border);vertical-align:top}
.console-table th{font-weight:600;color:var(--white);background:var(--raised);white-space:nowrap}
.console-table tr:last-child td{border-bottom:0}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;font-size:12px}
.inline-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));align-items:end}
.empty-state{padding:24px;border:1px dashed var(--border);border-radius:12px;color:var(--muted);text-align:center}
#native-connectors{max-width:820px;margin:24px 0 32px;min-width:0}
.native-add{padding:24px 0;border-top:1px solid var(--border);margin-top:24px}
.native-add h2{font-size:24px;letter-spacing:-.04em}
.native-add .primary{width:auto;min-width:140px}
.native-advanced{margin:16px 0;padding:12px 0;border-bottom:1px solid var(--border);min-width:0;overflow-wrap:anywhere}
.native-advanced summary{cursor:pointer;color:var(--white);font-weight:500;padding:4px 0}
.native-advanced[open]>summary{margin-bottom:16px}
.native-add .field{max-width:640px}
@media(max-width:640px){.native-add .primary{width:100%}#native-connectors .panel{margin-top:12px;padding:16px}}

nav[aria-label="Administration"]{display:flex;flex-wrap:wrap;align-items:center;gap:12px;padding:12px 0 20px;border-bottom:1px solid var(--border)}
nav[aria-label="Administration"] a{padding:6px 8px}
#overview{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr))}
#overview .panel{margin-top:0}dl{overflow-wrap:anywhere}dd{margin:0 0 12px;color:var(--white)}
@media(max-width:700px){#overview{grid-template-columns:1fr}}
/* Motion system: local, finite, interruptible; no remote assets. */
:root{--motion-fast:140ms;--motion-state:220ms;--motion-enter:300ms;--motion-ease:cubic-bezier(.22,1,.36,1)}
main:not(.login-layout) .brand{margin-bottom:20px}
main:has(nav[aria-label="Administration"]) .eyebrow{margin-bottom:8px}
nav[aria-label="Administration"]{gap:6px;align-items:center;border-bottom:1px solid var(--border);font-size:0;padding-bottom:12px}
nav[aria-label="Administration"] a{font-size:14px;text-decoration:none;min-height:44px;display:inline-flex;align-items:center;padding:8px 14px;border-radius:100px;color:var(--muted);transition:background-color var(--motion-state),color var(--motion-fast),transform var(--motion-fast) var(--motion-ease)}
nav[aria-label="Administration"] a:hover,nav[aria-label="Administration"] a[aria-current]{background:var(--raised);color:var(--white)}
nav[aria-label="Administration"] a:active{transform:scale(.97)}
main:not(.login-layout) button{transition:transform var(--motion-fast) var(--motion-ease),background-color var(--motion-state),border-color var(--motion-state)}
main:not(.login-layout) button:active:not(:disabled){transform:scale(.98)}
main:not(.login-layout) input,main:not(.login-layout) select{transition:border-color var(--motion-fast),background-color var(--motion-state)}
main:not(.login-layout) input:focus,main:not(.login-layout) select:focus{border-color:var(--accent)}
.permission-check{border-radius:8px;transition:background-color var(--motion-state)}
.permissions li:has(input:checked){background:rgba(255,255,255,.035)}
@keyframes coneale-enter{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
@media(prefers-reduced-motion:no-preference){
 main:not(.login-layout)>.identity,main:not(.login-layout)>nav,main:not(.login-layout)>section,main:not(.login-layout)>#overview{animation:coneale-enter var(--motion-enter) var(--motion-ease) both}
 #overview>.panel:nth-child(2){animation:coneale-enter 300ms var(--motion-ease) 30ms both}
 #overview>.panel:nth-child(3){animation:coneale-enter 300ms var(--motion-ease) 60ms both}
 #overview>.panel:nth-child(4){animation:coneale-enter 300ms var(--motion-ease) 90ms both}
 details[open]>:not(summary){animation:coneale-enter var(--motion-state) var(--motion-ease) both}
}
@media(prefers-reduced-motion:reduce){main:not(.login-layout) *{animation:none!important;transition:none!important;transform:none!important}}
/* Live infrastructure health sparklines */
.node-health-head{display:flex;align-items:center;justify-content:space-between;gap:12px}
.node-health-head h2{margin:0}
.node-health-card{display:grid;gap:12px}
.node-health-metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.node-health-metrics>div{min-width:0;border:1px solid var(--border);background:var(--raised);border-radius:10px;padding:10px}
.node-health-metrics span{display:block;font-size:12px;color:var(--muted)}
.node-health-metrics strong{display:block;color:var(--white);font-size:21px;margin:2px 0}
.health-spark{display:block;width:100%;height:42px;overflow:visible}
.health-spark polyline{fill:none;stroke:var(--accent);stroke-width:2.5;stroke-linecap:round;stroke-linejoin:round}
.telemetry-empty{font-size:11px;color:var(--muted);margin:4px 0}
.node-window-label{display:flex;align-items:center;gap:12px;margin:0}
.node-window-label select{max-width:160px;min-height:38px;font-size:14px}
.node-health-heading{display:flex;justify-content:space-between;align-items:end;gap:16px;margin-bottom:14px}
.node-health-heading h2{margin-bottom:4px}
@media(max-width:480px){.node-health-metrics{grid-template-columns:1fr}.node-health-heading{display:block}}
/* Shared integration layout: stable provider rows and state feedback. */
#integrations,.integration-review,.integration-connect,#native-connectors{max-width:none;min-width:0}
.integration-list{display:grid;gap:10px;margin:22px 0}
.integration-list>h2{margin-bottom:4px}
.integration-row{display:grid;grid-template-columns:40px minmax(0,1fr);align-items:center;gap:16px;padding:16px 18px;border-bottom:1px solid var(--border);min-width:0}
.integration-mark{display:grid;place-items:center;width:40px;height:40px;border:1px solid var(--border);border-radius:12px;background:var(--raised);color:var(--white);font-size:12px;font-weight:650;letter-spacing:.04em}
.integration-summary .integration-health{font-size:13px;color:var(--muted)}
.integration-summary{min-width:0}.integration-summary h2{margin:0 0 3px;font-size:17px}.integration-summary p{margin:0;font-size:13px;overflow-wrap:anywhere}.integration-summary p:last-child{margin-top:5px;color:var(--white)}
.status-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:8px;background:#999}.status-dot.is-enabled{background:var(--white)}.status-dot.is-disabled{background:#999}
.integration-row details{grid-column:2/-1;min-width:0}.integration-row summary,.integration-review summary,.advanced-admin summary{cursor:pointer;color:var(--white);padding:8px 0}
.integration-row form{grid-column:2/-1}.integration-row .actions{display:flex;flex-wrap:wrap}.integration-row button{width:auto}
.integration-connect,.integration-review{margin:32px 0;padding:24px 0;border-top:1px solid var(--border)}
.integration-connect form{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:end;gap:12px;max-width:900px}.integration-connect label{grid-column:1/-1;margin-bottom:-8px}.integration-connect input{grid-column:1}.integration-connect button{width:auto;min-width:140px}
.integration-tools{list-style:none;margin:20px 0;padding:0;border-top:1px solid var(--border)}
.integration-tools li{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:16px;align-items:center;padding:16px 0;border-bottom:1px solid var(--border)}
.integration-tools li>div{min-width:0}.integration-tools p{margin:4px 0}.integration-tools label{display:flex;align-items:center;gap:8px;white-space:nowrap}.integration-tools input[type=checkbox],.integration-review input[type=checkbox]{width:18px;height:18px;min-height:18px;padding:0;accent-color:var(--accent)}
.integration-review>form>label:not(.integration-tools label){display:flex;align-items:center;gap:10px}
.integration-review fieldset{border:0;padding:0;margin:20px 0}.integration-review legend{color:var(--white);font-weight:500;margin-bottom:8px}.integration-client-row{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;border-bottom:1px solid var(--border);padding:8px 0}.integration-client,.write-review{display:flex;align-items:center;gap:9px;margin:10px 0}.integration-client input,.write-review input{width:18px;height:18px;min-height:18px;padding:0;accent-color:var(--accent)}
.permission-presets{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}.permission-presets button[aria-pressed="true"]{border-color:var(--accent);color:var(--white);background:var(--raised)}
.integration-auth-fallback,.integration-oauth-compat{margin:24px 0;padding:20px 0;border-top:1px solid var(--border)}
.integration-auth-fallback form{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px;align-items:end;max-width:900px}.integration-auth-fallback label{grid-column:1/-1}.integration-auth-fallback input{min-width:0}
.client-permissions{padding:14px 0;border-top:1px solid var(--border)}.client-permissions h3{font-size:15px;color:var(--white);font-weight:500}.integration-tool-grants{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 12px}.integration-tool-grants label{display:flex;gap:8px;align-items:center;font-size:13px}.integration-tool-grants input{width:16px;height:16px;min-height:16px;padding:0;accent-color:var(--accent)}.client-permissions button{max-width:250px}
.advanced-admin{margin-top:28px;border-top:1px solid var(--border);padding-top:12px}
@media(prefers-reduced-motion:no-preference){
 @view-transition{navigation:auto}
 ::view-transition-old(root){animation:coneale-page-out 120ms ease-out both}
 ::view-transition-new(root){animation:coneale-page-in 220ms cubic-bezier(.22,1,.36,1) both}
 .admin-feedback,button[aria-busy=true]{animation:coneale-enter 220ms var(--motion-ease) both}
 #integrations{view-transition-name:integration-list}
 .integration-review{view-transition-name:integration-review}
 .integration-connect{view-transition-name:integration-connect}
 details::details-content{height:0;overflow:clip;transition:content-visibility var(--motion-state) allow-discrete,height var(--motion-state) var(--motion-ease)}
 details[open]::details-content{height:auto}
}
@keyframes coneale-page-out{to{opacity:0;transform:translateY(-3px)}}
@keyframes coneale-page-in{from{opacity:0;transform:translateY(5px)}to{opacity:1;transform:translateY(0)}}
@media(max-width:700px){.integration-row{grid-template-columns:36px minmax(0,1fr);gap:10px}.integration-row>details,.integration-row>form{grid-column:1/-1}.integration-connect form{grid-template-columns:1fr}.integration-connect input,.integration-connect button{grid-column:1;width:100%}.integration-tools li{grid-template-columns:minmax(0,1fr) auto}.integration-tools li>div{grid-column:1/-1}.integration-tools li>label{font-size:13px}.integration-tool-grants,.integration-client-row{grid-template-columns:1fr}}
@media(max-width:700px){.integration-auth-fallback form{grid-template-columns:1fr}.integration-auth-fallback button{width:100%}}
:root[data-theme="light"]{color-scheme:light;--canvas:#f5f6f8;--card:#ffffff;--raised:#eef0f3;--floating:#e5e8ec;--white:#151a21;--muted:#58616c;--border:rgba(21,26,33,.17);--accent:#0075ff}
@media(prefers-color-scheme:light){:root:not([data-theme="dark"]){color-scheme:light;--canvas:#f5f6f8;--card:#ffffff;--raised:#eef0f3;--floating:#e5e8ec;--white:#151a21;--muted:#58616c;--border:rgba(21,26,33,.17);--accent:#0075ff}}
.theme-toggle{width:auto;min-height:40px;padding:8px 12px;margin:8px 0;border:1px solid var(--border);background:transparent;color:var(--white)}
main:has([data-theme-toggle]){overflow-wrap:anywhere}
main:has([data-theme-toggle]) :focus-visible{outline:2px solid var(--accent);outline-offset:3px}
main:has([data-theme-toggle]) button.primary{color:#ffffff;background:#0068df}
.consent-controls{display:grid;gap:10px;padding:12px 0;margin-bottom:8px;border-bottom:1px solid var(--border)}
.consent-control-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
.consent-control-buttons{display:flex;flex-wrap:wrap;gap:8px}
.consent-control-buttons button{width:auto;min-height:40px;padding:8px 12px;font-size:13px}
@media(max-width:640px){.consent-control-buttons{width:100%}.consent-control-buttons button{flex:1 1 auto}}
nav[aria-label="Administration"] a[aria-current]{box-shadow:inset 0 -2px var(--accent)}
.admin-feedback{padding:12px 16px;background:var(--card);border-radius:10px;color:var(--white)}
.admin-feedback[role=alert]{border-inline-start:4px solid currentColor}
button[aria-busy=true]{cursor:progress;opacity:.8}
.integration-connect,.integration-review,.integration-auth-fallback{margin:0 0 16px;padding:20px 0;border-top:0}
.integration-connect form,.integration-auth-fallback form{max-width:720px}
.integration-connect button,.integration-auth-fallback button{min-height:48px}
.integration-review fieldset{min-inline-size:0}
.integration-review pre,.integration-row pre{overflow:auto;max-height:20rem}
.integration-review .primary,.permission-presets button{width:auto}
.permission-presets button[aria-pressed=true]{box-shadow:inset 0 0 0 2px var(--accent)}
.selection-count{color:var(--white);font-weight:500}
.integration-row .actions{margin:0}
@media(max-width:700px){
 main:has([data-theme-toggle]){padding:20px 16px}
 nav[aria-label="Administration"] a{padding:8px}
 .integration-row{padding:16px 0;gap:12px}
 .integration-mark{width:36px;height:36px}
 .integration-row button,.permission-presets button{flex:1 1 auto}
 .integration-review .primary{width:100%}
 .integration-tools li{gap:8px;grid-template-columns:repeat(2,minmax(0,1fr))}
 .integration-tools li>label{min-height:44px;margin:0;white-space:normal}
}
/* Coneale authentication: Morphic tokens, restrained motion, no remote assets. */
.login-layout{--ease-out:cubic-bezier(.22,1,.36,1);max-width:1080px;min-height:100svh;display:grid;align-content:center;gap:0;padding:40px 24px;position:relative}
.login-layout .identity{max-width:490px}
.login-layout .brand{margin-bottom:40px;gap:12px;font-weight:600;letter-spacing:-.6px}
.login-layout .mark{width:40px;height:40px;border-radius:13px;background:linear-gradient(145deg,#333,#151515);border-color:rgba(229,231,235,.23);font-size:22px;font-weight:600;box-shadow:inset 0 1px rgba(255,255,255,.09)}
.login-layout .eyebrow{color:#b5b5b5;display:flex;align-items:center;gap:8px;letter-spacing:.12em;font-size:11px;font-weight:600;margin-bottom:16px}
.login-layout .eyebrow:before{content:"";width:16px;height:1px;background:var(--muted)}
.login-layout h1{font-size:clamp(36px,5vw,52px);letter-spacing:-.055em;line-height:1.08;margin-bottom:24px}
.login-layout h1 span{font-size:clamp(16px,2vw,20px);letter-spacing:-.025em;line-height:1.45;font-weight:400;margin-top:14px}
.login-layout .panel{background:linear-gradient(155deg,#212121,#151515);border:1px solid rgba(229,231,235,.17);border-radius:24px;padding:clamp(20px,4vw,32px);margin:0;box-shadow:0 24px 64px rgba(0,0,0,.35)}
.login-layout .field{margin-bottom:20px}
.login-layout label{font-size:13px;font-weight:600;margin-bottom:8px}
.login-layout input,.login-layout select{background:#101010;border-color:rgba(229,231,235,.18);border-radius:12px;min-height:52px;padding:13px 14px;transition:border-color 160ms ease,background-color 160ms ease,box-shadow 180ms ease}
.login-layout input:focus,.login-layout select:focus{border-color:var(--accent);background:#171717;box-shadow:0 0 0 3px rgba(0,117,255,.16)}
.login-layout input::placeholder{color:#999}
.login-layout button.primary{position:relative;min-height:52px;border-radius:12px;background:#0068df;transition:transform 150ms var(--ease-out),background-color 150ms ease,box-shadow 150ms ease;box-shadow:inset 0 1px rgba(255,255,255,.16);font-weight:600}
.login-layout button.primary:hover:not(:disabled){background:#006fef;filter:none}
.login-layout button.primary:active:not(:disabled){transform:scale(.98)}
.login-layout form[aria-busy="true"] button.primary:after{content:"";display:inline-block;width:12px;height:12px;border:2px solid rgba(255,255,255,.4);border-top-color:white;border-radius:50%;margin-left:10px;vertical-align:-2px;animation:login-spin .75s linear infinite}
.login-layout .status{min-height:0;margin:0;color:#b5b5b5}
.login-layout .status:not(:empty){min-height:20px;margin-top:12px}
.login-layout footer{margin-top:16px;color:#a8a8a8;font-size:12px}
.login-layout .error{border-radius:8px;background:#292929}

.login-layout .method-field{border:0;padding:0;min-width:0;margin:0 0 20px}
.login-layout .method-field legend{font-size:13px;font-weight:600;color:var(--white);padding:0;margin:0 0 8px}
.login-layout .method-options{position:relative;isolation:isolate;display:grid;grid-template-columns:1fr 1fr;gap:4px;background:#101010;padding:4px;border:1px solid rgba(229,231,235,.15);border-radius:13px}
.login-layout .method-options:before{content:"";position:absolute;z-index:-1;top:4px;bottom:4px;left:4px;width:calc((100% - 12px)/2);border-radius:9px;background:#333;box-shadow:inset 0 0 0 1px rgba(229,231,235,.12);transition:transform 240ms var(--ease-out)}
.login-layout .method-options:has(input[value="password"]:checked):before{transform:translateX(calc(100% + 4px))}
.login-layout .method-options label{position:relative;display:grid;place-items:center;min-height:44px;min-width:0;margin:0;cursor:pointer;border-radius:9px;color:var(--muted);transition:color 160ms ease}
.login-layout .method-options label:has(input:checked){color:white}
.login-layout .method-options label:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:2px}
.login-layout .method-options input{position:absolute;opacity:0;width:1px;height:1px;min-height:0;padding:0;border:0}
.login-layout .method-options label:active span{transform:scale(.97)}
.login-layout .method-options span{transition:transform 120ms ease;text-align:center}
@media(prefers-reduced-motion:reduce){.login-layout .method-options:before{transition:none}.login-layout .method-options label:active span{transform:none}}

@keyframes login-enter{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}
@keyframes login-spin{to{transform:rotate(360deg)}}
@media(min-width:800px){.login-layout{grid-template-columns:minmax(0,1fr) minmax(320px,440px);column-gap:clamp(40px,7vw,100px);padding:64px 40px;align-items:center}.login-layout .identity{grid-column:1;grid-row:1/3}.login-layout .panel{grid-column:2;grid-row:1}.login-layout footer{grid-column:2;grid-row:2}}
@media(max-width:799px){.login-layout{max-width:460px}.login-layout .brand{margin-bottom:28px}}
@media(max-height:600px){.login-layout{align-content:start;padding-top:24px;padding-bottom:24px}}
@media(prefers-reduced-motion:no-preference){.login-layout .identity{animation:login-enter 360ms var(--ease-out) both}.login-layout .panel{animation:login-enter 400ms var(--ease-out) 35ms both}.login-layout footer{animation:login-enter 300ms var(--ease-out) 75ms both}}
@media(prefers-reduced-motion:reduce){.login-layout *{animation:none!important;transition:none!important}.login-layout button.primary:active:not(:disabled){transform:none}}

:root[data-theme="light"] .login-layout .panel{background:#ffffff;border-color:rgba(21,26,33,.17);box-shadow:0 24px 64px rgba(21,26,33,.08)}
:root[data-theme="light"] .login-layout .mark{background:linear-gradient(145deg,#ffffff,#eef0f3);border-color:rgba(21,26,33,.17);color:var(--white);box-shadow:none}
:root[data-theme="light"] .login-layout .eyebrow,:root[data-theme="light"] .login-layout .status,:root[data-theme="light"] .login-layout footer{color:var(--muted)}
:root[data-theme="light"] .login-layout input,:root[data-theme="light"] .login-layout select,:root[data-theme="light"] .login-layout .method-options{background:var(--raised);border-color:rgba(21,26,33,.17);color:var(--white)}
:root[data-theme="light"] .login-layout .method-options:before{background:#ffffff;box-shadow:0 1px 3px rgba(21,26,33,.12)}
:root[data-theme="light"] .login-layout .method-options label:has(input:checked){color:var(--white)}
:root[data-theme="light"] .login-layout .error{background:var(--raised);border-left-color:var(--accent)}
`;
const SCRIPT = `
const themeButton=document.querySelector('[data-theme-toggle]');
if(themeButton){
 const key='coneale-admin-theme';
 const apply=theme=>{document.documentElement.dataset.theme=theme;themeButton.textContent=theme==='light'?'Switch to dark theme':'Switch to light theme';themeButton.setAttribute('aria-pressed',theme==='light'?'true':'false');};
 let stored;try{stored=localStorage.getItem(key);}catch{}
 const systemLight=window.matchMedia('(prefers-color-scheme: light)');
 apply(stored==='light'||stored==='dark'?stored:systemLight.matches?'light':'dark');
 systemLight.addEventListener('change',event=>{if(!stored)apply(event.matches?'light':'dark');});
 themeButton.addEventListener('click',()=>{const next=document.documentElement.dataset.theme==='light'?'dark':'light';stored=next;try{localStorage.setItem(key,next);}catch{}apply(next);});
}
const consentForm=document.querySelector('form[data-consent-form]');
if(consentForm){
 const boxes=[...consentForm.querySelectorAll('input[type="checkbox"][name^="allow:"]:not(:disabled)')];
 const master=consentForm.querySelector('[data-consent-select-all]');
 const count=consentForm.querySelector('#consent-selection-count');
 const required=Number(count?.dataset.requiredCount||0);
 const selectBtn=consentForm.querySelector('[data-consent-action="select-all"]');
 const deselectBtn=consentForm.querySelector('[data-consent-action="deselect-all"]');
 const syncConsent=()=>{
  const selected=boxes.filter(b=>b.checked).length;
  const total=boxes.length;
  if(master){
   master.checked=total>0&&selected===total;
   master.indeterminate=selected>0&&selected<total;
   master.setAttribute('aria-checked',master.indeterminate?'mixed':String(master.checked));
  }
  if(count){
   const reqSuffix=required>0?' · '+required+' required ('+(selected+required)+' of '+(total+required)+' active)':'';
   count.textContent=selected+' of '+total+' optional selected'+reqSuffix;
  }
 };
 master?.addEventListener('change',()=>{const target=master.checked;for(const box of boxes)box.checked=target;syncConsent();});
 selectBtn?.addEventListener('click',()=>{for(const box of boxes)box.checked=true;syncConsent();});
 deselectBtn?.addEventListener('click',()=>{for(const box of boxes)box.checked=false;syncConsent();});
 for(const box of boxes)box.addEventListener('change',syncConsent);
 syncConsent();
}
const adminNav=document.querySelector('nav[aria-label="Administration"]');
if(adminNav){
 const links=[...adminNav.querySelectorAll('a[href]')];
 function syncNav(){
  const view=location.pathname.endsWith('/connections')
   ? new URL(location.href).searchParams.get('view')
   : location.pathname.split('/').pop();
  const standalone=['overview','skills'].includes(view);
  const hash=standalone?'#'+view:['#overview','#skills'].includes(location.hash)?location.hash:'';
  for(const link of links){
   const url=new URL(link.href,location.href);
   const active=(url.pathname===location.pathname&&url.hash===''&&!location.hash&&!new URL(location.href).searchParams.get('view'))
    ||((standalone||url.pathname===location.pathname)&&url.hash===hash);
   if(active)link.setAttribute('aria-current',hash&&!standalone?'location':'page');
   else link.removeAttribute('aria-current');
   if(active&&hash&&!standalone){
    const target=document.getElementById(hash.slice(1));
    const group=target?.closest('details');
    if(group)group.open=true;
    target?.scrollIntoView({block:'start'});
   }
  }
 }
 syncNav();window.addEventListener('hashchange',syncNav);
}
for(const row of document.querySelectorAll('.integration-tools li')){
 const include=row.querySelector('input[name="tool"]'),write=row.querySelector('input[name="write"]');
 write?.addEventListener('change',()=>{if(write.checked&&include)include.checked=true;});
}
for(const panel of document.querySelectorAll('.integration-review')){
 const rows=[...panel.querySelectorAll('.integration-tools li')];
 const count=panel.querySelector('.selection-count');
 function updateCount(){
  const checked=name=>panel.querySelectorAll('input[name="'+name+'"]:checked').length;
  if(count)count.textContent='Clients selected '+checked('client')+' · Tools '+checked('tool')+' of '+rows.length+' · Write enabled '+checked('write');
 }
 panel.addEventListener('change',event=>{
  if(event.target.matches('[name=tool],[name=write]')){
   for(const choice of panel.querySelectorAll('[data-permission-preset]'))choice.setAttribute('aria-pressed',String(choice.dataset.permissionPreset==='custom'));
  }
  updateCount();
 });
 updateCount();
 for(const button of panel.querySelectorAll('[data-permission-preset]'))button.addEventListener('click',()=>{
  const preset=button.dataset.permissionPreset;
  for(const row of rows){
   const include=row.querySelector('input[name="tool"]'),write=row.querySelector('input[name="write"]');
   const readOnly=include?.dataset.readOnly==='true';
   if(include)include.checked=preset==='read'?readOnly:preset==='read-write';
   if(write)write.checked=preset==='read-write'&&!readOnly;
  }
  updateCount();
  for(const choice of panel.querySelectorAll('[data-permission-preset]'))choice.setAttribute('aria-pressed',choice===button?'true':'false');
 });
}
for(const row of document.querySelectorAll('.integration-client-row')){
 const client=row.querySelector('input[name="client"]'),credential=row.querySelector('input[name="credential_client"]');
 credential?.addEventListener('change',()=>{if(credential.checked&&client)client.checked=true;});
}
const form=document.querySelector('form[data-login]');
if(form){
 const method=form.elements.namedItem('method'),email=form.querySelector('[name=email]'),cred=form.querySelector('[name=credential]'),label=document.getElementById('credential-label'),emailField=document.getElementById('email-field');
 function sync(clear){const totp=method.value==='totp';emailField.hidden=totp;email.required=!totp;cred.type=totp?'text':'password';cred.inputMode=totp?'numeric':'text';cred.autocomplete=totp?'one-time-code':'current-password';cred.maxLength=totp?6:1024;cred.placeholder=totp?'6-digit code':'Password';label.textContent=totp?'Authenticator code':'Password';if(totp)cred.pattern='[0-9]{6}';else cred.removeAttribute('pattern');if(clear)cred.value='';}
 const panel=form.closest('.panel');let panelMotion,fieldMotion,emailMotion;
 form.addEventListener('change',event=>{if(event.target.name!=='method')return;const start=panel?.getBoundingClientRect().height;panelMotion?.cancel();fieldMotion?.cancel();emailMotion?.cancel();sync(true);if(!window.matchMedia('(prefers-reduced-motion: reduce)').matches&&panel?.animate){const end=panel.getBoundingClientRect().height,field=cred.closest('.field');if(start!==end)panelMotion=panel.animate([{height:start+'px',overflow:'clip'},{height:end+'px',overflow:'clip'}],{duration:260,easing:'cubic-bezier(.22,1,.36,1)'});if(field?.animate)fieldMotion=field.animate([{opacity:.75,transform:'translateY(3px)'},{opacity:1,transform:'translateY(0)'}],{duration:180,easing:'cubic-bezier(.22,1,.36,1)'});if(!emailField.hidden&&emailField.animate)emailMotion=emailField.animate([{opacity:0,transform:'translateY(-3px)'},{opacity:1,transform:'translateY(0)'}],{duration:200,easing:'ease-out'});}});sync(false);
}
for(const f of document.querySelectorAll('form')){
 if(adminNav){
  // Named submitters must remain successful controls during native form serialization.
  let pending,original;
  f.addEventListener('submit',event=>{
   if(event.defaultPrevented)return;
   if(f.hasAttribute('aria-busy')){event.preventDefault();return;}
   f.setAttribute('aria-busy','true');
   pending=event.submitter;
   if(!pending)return;
   original=pending.textContent;
   pending.setAttribute('aria-busy','true');
   const labels={discover:'Discovering tools…',add:'Saving permissions…',test:'Testing…',grant:'Saving access…',remove:'Removing…',enable:'Enabling…',disable:'Disabling…'};
   pending.textContent=labels[pending.value]||'Working…';
  });
  window.addEventListener('pageshow',event=>{
   if(!event.persisted)return;
   f.removeAttribute('aria-busy');
   if(pending){pending.removeAttribute('aria-busy');pending.textContent=original;pending=null;}
  });
  continue;
 }
 const b=f.querySelector('button[type=submit]')||f.querySelector('button:not([type])'),original=b?.textContent;
 let timer;
 f.addEventListener('submit',event=>{f.setAttribute('aria-busy','true');if(event.submitter?.name){event.submitter.setAttribute('aria-busy','true');}if(b){b.disabled=true;b.textContent=b.dataset.pending||'Continuing…';}const status=document.getElementById('status');if(status){status.textContent='Processing your request…';clearTimeout(timer);timer=setTimeout(()=>{status.textContent='The authorization is taking longer than expected. If it does not complete, return to the requesting application and start a new sign-in. Do not submit this request twice.';},20000);}});
 window.addEventListener('pageshow',event=>{if(event.persisted){f.removeAttribute('aria-busy');clearTimeout(timer);if(b){b.disabled=false;b.textContent=original;}const status=document.getElementById('status');if(status)status.textContent='';}});
}

const nodeHealthCards=[...document.querySelectorAll('[data-node-health]')];
if(nodeHealthCards.length){
 const metricKeys=['cpu_percent','memory_used_percent','storage_used_percent'];
 const metricLabels={cpu_percent:'CPU',memory_used_percent:'RAM',storage_used_percent:'Disk'};
 const svgNS='http://www.w3.org/2000/svg';
 const numeric=value=>typeof value==='number'&&Number.isFinite(value);
 const renderMetric=(card,key,samples)=>{
  let wrap=card.querySelector('[data-metric="'+key+'"]')?.parentElement;
  if(!wrap)return;
  const values=samples.map(sample=>sample[key]).filter(numeric);
  let value=wrap.querySelector('strong');
  if(!value){value=document.createElement('strong');value.dataset.metric=key;wrap.insertBefore(value,wrap.firstChild);}
  value.textContent=values.length?values[values.length-1].toFixed(1)+'%':'—';
  let svg=wrap.querySelector('svg.health-spark');
  if(!svg){svg=document.createElementNS(svgNS,'svg');svg.setAttribute('viewBox','0 0 260 52');svg.setAttribute('role','img');svg.classList.add('health-spark');wrap.append(svg);}
  svg.replaceChildren();
  svg.setAttribute('aria-label',metricLabels[key]+' utilization history');
  wrap.querySelector('.telemetry-empty')?.remove();
  if(values.length<2){
   const note=document.createElement('p');note.className='telemetry-empty';
   note.textContent=values.length?'One sample received; collecting history…':'No telemetry samples received';
   wrap.append(note);return;
  }
  const low=Math.min(...values),span=Math.max(1,Math.max(...values)-low);
  const points=values.map((value,index)=>(index/(values.length-1)*260).toFixed(1)+','+(44-(value-low)/span*36).toFixed(1)).join(' ');
  const line=document.createElementNS(svgNS,'polyline');line.setAttribute('points',points);svg.append(line);
 };
 const refreshNodeCard=async card=>{
  const node=card.dataset.nodeId;
  const windowKey=card.querySelector('[data-node-window]')?.value||'1h';
  const url='/pi/auth/cloud/node-metrics?node='+encodeURIComponent(node)+'&window='+encodeURIComponent(windowKey);
  try{
   const response=await fetch(url,{credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json'}});
   if(!response.ok)throw new Error('HTTP '+response.status);
   const data=await response.json();
   const samples=Array.isArray(data.metrics)?data.metrics:[];
   let charts=card.querySelector('.node-health-metrics');
   if(!charts&&samples.length){
    card.querySelector('.empty-state')?.remove();
    charts=document.createElement('div');charts.className='node-health-metrics';
    card.insertBefore(charts,card.querySelector('.node-window-label'));
    for(const key of metricKeys){
     const column=document.createElement('div'),label=document.createElement('span'),strong=document.createElement('strong');
     label.textContent=metricLabels[key];strong.dataset.metric=key;column.append(label,strong);charts.append(column);
    }
   }
   for(const key of metricKeys)renderMetric(card,key,samples);
   const latest=samples[samples.length-1]||{};
   for(const key of ['load1','load5']){
    const target=card.querySelector('[data-metric="'+key+'"]');
    if(target)target.textContent=numeric(latest[key])?latest[key].toFixed(2):'—';
   }
   const heartbeat=card.querySelector('[data-node-seen]');
   if(heartbeat&&latest.recorded_at)heartbeat.textContent=new Date(latest.recorded_at).toLocaleString();
   card.dataset.telemetryState=samples.length?'reporting':'no-data';
  }catch{
   card.dataset.telemetryState='error';
   let note=card.querySelector('[data-telemetry-error]');
   if(!note){note=document.createElement('p');note.className='hint';note.dataset.telemetryError='true';card.append(note);}
   note.textContent='Telemetry refresh unavailable; last displayed sample retained.';
  }
 };
 for(const card of nodeHealthCards){
  card.querySelector('[data-node-window]')?.addEventListener('change',()=>refreshNodeCard(card));
  refreshNodeCard(card);
 }
 const refreshLabel=document.querySelector('[data-last-refresh]');
 const refreshAll=async()=>{
  await Promise.all(nodeHealthCards.map(refreshNodeCard));
  if(refreshLabel)refreshLabel.textContent='Last refreshed '+new Date().toLocaleTimeString()+' · next in 15 seconds';
 };
 window.setInterval(refreshAll,15000);
}
`;
const LABELS = {
 'beeper:read':['Read connected messages','Read data made available by the Beeper integration.'],
 'beeper:write':['Send and manage messages','Send messages and make the listed chat changes through Beeper.'],
 'integrations:write':['Use approved integration write tools','Invoke only the write tools enabled for this client in Coneale Integrations.'],
 'integrations:read':['Discover approved integrations','Discover integration names, reviewed tools and their schemas that this client may access.'],
 'box:execute':['Run Box tasks','Request execution in the connected Box.'],
 'box:read':['Read Box status','Inspect the connected Box.'],
 'context:read':['Read shared memory','Retrieve authorized shared context.'],
 'context:write':['Update shared memory','Store or modify shared context.'],
 'deploy:execute':['Deploy & sync infrastructure','Request reviewed deployments, cloud provider sync, and Pages publishing on enrolled targets.'],
 'files:read':['Read device files','Retrieve authorized files.'],
 'files:write':['Modify device files','Request file creation and changes.'],
 'nodes:read':['View devices, cloud & browser status','List enrolled nodes, cloud inventory, CLI capabilities, deployment status, and authorized browser sessions.'],
 'services:manage':['Manage services','Request changes to device services.'],
 'sessions:read':['Read conversations','Retrieve authorized Coneale conversation history.'],
 'terminal:execute':['Execute commands','Request terminal operations on registered devices.'],
 'portfolio:admin':['Portfolio owner administration','Sign in as the owner to edit and publish website content, manage messages and generate private résumés.'],
 'portfolio:read':['Read portfolio drafts','Read private website content drafts.'],
 'portfolio:edit':['Edit portfolio drafts','Modify drafts without publishing.'],
 'portfolio:publish':['Publish portfolio','Authorize publication of reviewed website content.'],
 'portfolio:resume':['Generate private résumés','Use private résumé evidence to generate and retrieve PDFs.'],
 'openid':['Verify identity','Identify the signed-in owner.'],
 'offline_access':['Maintain access','Allow renewal of access without signing in every time.'],
};
export function loginBody(uid, error='') {
  return `<div class="panel">${error ? '<p class="error" role="alert">'+escapeHtml(error)+'</p>' : ''}<form data-login method="post" action="/pi/auth/interaction/${encodeURIComponent(uid)}/login"><input type="hidden" name="csrf" value="{{CSRF}}"><fieldset class="field method-field"><legend>Sign-in method</legend><div class="method-options"><label><input type="radio" name="method" value="totp" checked><span>Authenticator</span></label><label><input type="radio" name="method" value="password"><span>Password</span></label></div></fieldset><div class="field" id="email-field"><label for="email">Email</label><input id="email" name="email" type="email" autocomplete="username" placeholder="Owner email"></div><div class="field"><label id="credential-label" for="credential">Password or authenticator code</label><input id="credential" name="credential" type="password" autocomplete="current-password" required maxlength="1024"></div><button class="primary" type="submit" data-pending="Signing in…">Continue</button><p id="status" class="status" role="status"></p></form></div><footer>Private owner access · Credentials stay with Coneale.</footer>`;
}
export function consentBody(uid, client, scopes, {clientId='', implicitRefresh=false, defaultDuration=7776000}={}) {
  if(clientId==='coneale-web'){
    const action='/pi/auth/interaction/'+encodeURIComponent(uid);
    return `<p><strong class=\"client\">${escapeHtml(client)}</strong> requests a private sign-in.</p><div class=\"panel\"><h2>Allow owner sign-in?</h2><p>Coneale receives only your account identifier so it can verify that you are the owner. This client receives no device, file, terminal, or integration permissions.</p><form method=\"post\" action=\"${action}/consent\"><input type=\"hidden\" name=\"csrf\" value=\"{{CSRF}}\"><input type=\"hidden\" name=\"consent_version\" value=\"1\"><button class=\"primary\" type=\"submit\" data-pending=\"Continuing…\">Continue to Coneale</button></form><div class=\"actions\"><form method=\"post\" action=\"${action}/deny\"><input type=\"hidden\" name=\"csrf\" value=\"{{CSRF}}\"><button class=\"secondary\" type=\"submit\">Cancel</button></form></div><p id=\"status\" class=\"status\" role=\"status\"></p></div><footer>You can revoke this application grant from the central session manager.</footer>`;
  }
  const optionalScopes=scopes.filter(scope=>scope!=='openid');
  const requiredCount=scopes.length-optionalScopes.length;
  const items=scopes.map(scope=>{
    const [title,desc]=LABELS[scope]||[scope,''];
    const mandatory=scope==='openid';
    return `<li><label class="permission-check"><input type="checkbox" name="allow:${escapeHtml(scope)}" value="yes" ${mandatory?'checked disabled':''}><span><strong>${escapeHtml(title)}</strong><small>${escapeHtml(desc)}${mandatory?' (Required for OpenID sign-in.)':''}</small><code>${escapeHtml(scope)}</code></span></label></li>`;
  }).join('');
  const action='/pi/auth/interaction/'+encodeURIComponent(uid);
  const persist=implicitRefresh?'<div class="field"><label class="permission-check"><input type="checkbox" name="implicit_refresh" value="yes"><span><strong>Keep this ChatGPT connection signed in</strong><small>Allow refresh tokens until the chosen grant expiry, even when the application omits offline_access.</small></span></label></div>':'';
  const countText=`0 of ${optionalScopes.length} optional selected`+(requiredCount>0?` · ${requiredCount} required (${requiredCount} of ${scopes.length} active)`:'');
  const controls=optionalScopes.length>0?`<div class="consent-controls"><div class="consent-control-bar"><label class="permission-check"><input type="checkbox" data-consent-select-all aria-controls="consent-permissions"><span><strong>Select all optional permissions</strong><small>Selects only permissions requested by this client.</small></span></label><div class="consent-control-buttons" role="group" aria-label="Permission selection shortcuts"><button type="button" class="secondary" data-consent-action="select-all">Select all</button><button type="button" class="secondary" data-consent-action="deselect-all">Deselect all</button></div></div><p class="selection-count" id="consent-selection-count" role="status" aria-live="polite" data-required-count="${requiredCount}">${escapeHtml(countText)}</p></div>`:'';
  const durationOpts=[[3600,'1 hour'],[86400,'1 day'],[604800,'7 days'],[2592000,'30 days'],[7776000,'90 days']].map(([sec,label])=>`<option value="${sec}"${Number(defaultDuration)===sec?' selected':''}>${label}</option>`).join('');
  return `<p><strong class="client">${escapeHtml(client)}</strong> requests access.</p><p>Application identity: <code>${escapeHtml(clientId)}</code></p><div class="panel"><h2>Choose permissions</h2><form data-consent-form method="post" action="${action}/consent"><input type="hidden" name="csrf" value="{{CSRF}}"><input type="hidden" name="consent_version" value="1">${controls}<ul class="permissions" id="consent-permissions">${items}</ul><div class="notice">Only selected permissions will be granted. Terminal access permits broad device access and can reach files and applications; grant it only to trusted clients. Sensitive operations still require separate owner approval. Reauthorization replaces the prior grant for this browser session. Review other existing grants in the session manager.</div>${persist}<div class="field"><label for="duration">Access validity</label><select id="duration" name="duration">${durationOpts}</select></div><button class="primary" type="submit" data-pending="Authorizing…">Allow access</button></form><div class="actions"><form method="post" action="${action}/deny"><input type="hidden" name="csrf" value="{{CSRF}}"><button class="secondary" type="submit" data-pending="Cancelling…">Cancel</button></form></div><p id="status" class="status" role="status"></p></div><footer>After approval, you will return to the requesting application.</footer>`;
}
export function renderInteraction({title,subtitle,body,csrf='',clientId=''}) {
  const nonce=randomBytes(18).toString('base64');
  // Chromium applies form-action to authorization redirects as well as the POST.
  // Use only the exact pre-registered callback for each portfolio client; never
  // interpolate an arbitrary request-supplied redirect URI into CSP.
  const callback = clientId === 'coneale-web' ? 'https://ai.bchbenjamin.in/api/hermes/oidc/callback' : clientId === 'portfolio-admin' ? PORTFOLIO_REDIRECT : clientId === 'portfolio-agent' ? PORTFOLIO_AGENT_REDIRECT : 'https://chatgpt.com';
  const policy=`default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}'; connect-src 'self'; form-action 'self' ${callback}; base-uri 'none'; frame-ancestors 'none'`;
  const owner=body.includes('nav aria-label="Administration"');
  const wrappedBody=owner&&!body.includes('class="console-shell"')&&body.includes('</nav>')
    ? '<div class="console-shell">'+body.replace('</nav>','</nav><div class="console-main">')+'</div></div>'
    : body;
  return {policy,html:`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><title>${escapeHtml(title)} · Coneale</title><style nonce="${nonce}">${CSS}</style></head><body><main${body.includes('form data-login')?' class="login-layout"':''}><header class="identity"><div class="brand"><span class="mark" aria-hidden="true">C</span>Coneale</div><p class="eyebrow">Private identity</p><h1>${escapeHtml(title)}${subtitle?'<span>'+escapeHtml(subtitle)+'</span>':''}</h1><button type="button" class="theme-toggle" data-theme-toggle aria-pressed="false">Switch to light theme</button></header>${wrappedBody.replaceAll('{{CSRF}}',escapeHtml(csrf))}</main><script nonce="${nonce}">${SCRIPT}</script></body></html>`};
}
