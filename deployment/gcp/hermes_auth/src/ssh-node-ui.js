// SSH registrations are access policies, never implicitly enrolled execution workers.
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function sshNodePanel(inventory, candidates) {
  if (!inventory || !candidates) return '<section class="panel ssh-nodes"><h2>SSH devices</h2><p role="status">SSH inventory unavailable. Check the reviewed controller configuration and service identity.</p></section>';
  const fields = (row, targetControl) => '<input type="hidden" name="csrf" value="{{CSRF}}">'+targetControl
    +'<label>Display name<input name="label" required maxlength="100" value="'+escapeHtml(row.label||'')+'"></label>'
    +'<label>Access policy<select name="policy">'+['read_only','operator','admin'].map(p=>'<option'+(p===row.policy?' selected':'')+'>'+p+'</option>').join('')+'</select></label>'
    +'<label>Authorized client IDs (one per line)<textarea name="clients" rows="2">'+escapeHtml((row.allowed_client_ids||[]).join('\n'))+'</textarea></label>'
    +'<label class="permission-check"><input type="checkbox" name="enabled" value="yes"'+(row.enabled?' checked':'')+'>Enable SSH access policy</label>';
  const rows = (inventory.ssh_nodes||[]).map(row=>'<article class="console-card"><h3>'+escapeHtml(row.label)+'</h3><p>'+escapeHtml(row.health)+' · '+(row.enabled?'Enabled':'Disabled')+' · SSH only</p><p class="hint">Last check: '+escapeHtml(row.checked_at||'Not checked')+'</p>'
    +'<form method="post" action="/pi/auth/nodes">'+fields(row,'<input type="hidden" name="target" value="'+escapeHtml(row.target)+'">')
    +'<div class="actions"><button name="action" value="ssh-configure">Save policy</button><button name="action" value="ssh-validate">Validate connection</button></div>'
    +'<details><summary>Remove SSH registration</summary><p>Removes this access-policy registration only. SSH keys, existing owner policies and the machine remain unchanged.</p><label>Type the target name<input name="confirm_target" placeholder="'+escapeHtml(row.target)+'"></label><button name="action" value="ssh-remove">Remove registration</button></details></form></article>').join('');
  const options=(candidates.devices||[]).map(d=>'<option value="'+escapeHtml(d.target)+'">'+escapeHtml(d.target)+' · '+escapeHtml(d.host)+'</option>').join('');
  return '<section class="panel ssh-nodes"><h2>SSH devices</h2><p>Manage reviewed SSH targets independently of worker enrollment. These registrations do not receive automatic task placement. Existing command restrictions and independent approvals still apply.</p>'+rows
    +(options?'<details><summary>Register an existing SSH device</summary><form method="post" action="/pi/auth/nodes">'+fields({policy:'read_only'},'<label>Reviewed device<select name="target">'+options+'</select></label>')+'<button name="action" value="ssh-configure">Register SSH node</button></form></details>':'<p>No reviewed SSH targets are available for registration.</p>')+'</section>';
}
