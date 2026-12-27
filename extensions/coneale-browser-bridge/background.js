const SESSION_KEY = 'coneale_browser_session';
const EXPIRY_ALARM = 'coneale_session_expiry';

async function syncBadge() {
  const { [SESSION_KEY]: session } = await chrome.storage.local.get(SESSION_KEY);
  if (session && session.active && Date.now() < session.expiresAt) {
    await chrome.action.setBadgeText({ text: 'ON' });
    await chrome.action.setBadgeBackgroundColor({ color: '#0075ff' });
  } else {
    if (session && session.active) {
      await chrome.storage.local.set({ [SESSION_KEY]: { ...session, active: false, status: 'expired' } });
    }
    await chrome.action.setBadgeText({ text: '' });
  }
}

chrome.runtime.onInstalled.addListener(() => {
  void syncBadge();
});

chrome.runtime.onStartup.addListener(() => {
  void syncBadge();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === EXPIRY_ALARM) {
    void chrome.storage.local.get(SESSION_KEY).then(async ({ [SESSION_KEY]: session }) => {
      if (session) {
        await chrome.storage.local.set({ [SESSION_KEY]: { ...session, active: false, status: 'expired' } });
      }
      await syncBadge();
    });
  }
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    if (message?.type === 'connect') {
      const ttlSeconds = Math.max(60, Math.min(Number(message.ttlSeconds || 3600), 14400));
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      const expiresAt = Date.now() + ttlSeconds * 1000;
      const session = {
        active: true,
        status: 'active',
        sessionId: 'ext_' + crypto.randomUUID().replace(/-/g, '').slice(0, 20),
        authorizedTabId: tab?.id ?? null,
        authorizedTabTitle: tab?.title ?? 'Current tab',
        authorizedTabUrl: tab?.url ?? '',
        permissions: message.permissions || ['page:inspect', 'tab:screenshot'],
        createdAt: Date.now(),
        expiresAt,
      };
      await chrome.storage.local.set({ [SESSION_KEY]: session });
      await chrome.alarms.create(EXPIRY_ALARM, { when: expiresAt });
      await syncBadge();
      sendResponse({ ok: true, session });
      return;
    }
    if (message?.type === 'disconnect') {
      await chrome.alarms.clear(EXPIRY_ALARM);
      await chrome.storage.local.remove(SESSION_KEY);
      await syncBadge();
      sendResponse({ ok: true, status: 'revoked' });
      return;
    }
    if (message?.type === 'status') {
      await syncBadge();
      const { [SESSION_KEY]: session } = await chrome.storage.local.get(SESSION_KEY);
      sendResponse({ ok: true, session: session || null });
      return;
    }
    sendResponse({ ok: false, error: 'Unsupported message' });
  })();
  return true;
});
