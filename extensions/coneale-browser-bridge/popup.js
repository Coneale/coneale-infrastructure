const badge = document.getElementById('status-badge');
const detail = document.getElementById('status-detail');
const connectBox = document.getElementById('connect-controls');
const disconnectBox = document.getElementById('disconnect-controls');

function render(session) {
  if (session && session.active && Date.now() < session.expiresAt) {
    badge.className = 'badge on';
    badge.textContent = 'Connected to Coneale';
    const mins = Math.max(1, Math.round((session.expiresAt - Date.now()) / 60000));
    detail.textContent = `Authorized tab: ${session.authorizedTabTitle} (${mins}m remaining).`;
    connectBox.hidden = true;
    disconnectBox.hidden = false;
  } else {
    badge.className = 'badge off';
    badge.textContent = 'Disconnected';
    detail.textContent = 'No active session. Only explicitly authorized tabs are shared while connected.';
    connectBox.hidden = false;
    disconnectBox.hidden = true;
  }
}

chrome.runtime.sendMessage({ type: 'status' }, (res) => render(res?.session || null));

document.getElementById('connect-btn').addEventListener('click', () => {
  const ttlSeconds = Number(document.getElementById('ttl').value || 3600);
  chrome.runtime.sendMessage({ type: 'connect', ttlSeconds }, (res) => render(res?.session || null));
});

document.getElementById('disconnect-btn').addEventListener('click', () => {
  chrome.runtime.sendMessage({ type: 'disconnect' }, () => render(null));
});
