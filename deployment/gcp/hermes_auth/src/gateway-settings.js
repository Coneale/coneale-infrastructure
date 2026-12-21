import {escapeHtml} from './interaction-ui.js';
function statusPill(value){return '<span>'+escapeHtml(String(value))+'</span>';}
export function renderGatewaySettings(status){
  const release=status?.installed_release;
  const body='<p><a href="/pi/auth/settings">Settings</a> / Coneale Gateway</p>'
    +'<section><h2>Coneale Gateway</h2><p>Model routing is part of Coneale. Its services, credentials, database and release lifecycle remain isolated from the controller.</p>'
    +'<dl><dt>Local service</dt><dd>'+statusPill(status?.health||'unavailable')+'</dd>'
    +'<dt>Reported release</dt><dd class="mono">'+escapeHtml(release?.source_revision||'No installed release reported')+'</dd>'
    +'<dt>Upstream runtime</dt><dd>'+escapeHtml(release?.upstream_version||'Not reported')+'</dd>'
    +'<dt>Inference acceptance</dt><dd>Not tested by this status page</dd></dl>'
    +'<p>CLI/API base: <code>https://ai.bchbenjamin.in</code>. Existing <code>/codex</code>, <code>/claude</code> and supported API paths remain reserved for inference.</p>'
    +'<p>Provider, model and API-key management become available after the approved gateway management API is deployed. No credentials are exposed by this page.</p>'
    +'<p>Gateway updates retain signed-artifact verification, independent owner approval and rollback.</p></section>';
  return body;
}
