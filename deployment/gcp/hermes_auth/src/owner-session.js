export const OWNER_SESSION_MS = 12 * 60 * 60 * 1000;
export function ownerSessionExpiry(now = Date.now()) { return now + OWNER_SESSION_MS; }
export function isOwnerSessionActive(value, now = Date.now()) { const expiry=Number(value); return Number.isFinite(expiry) && expiry>now && expiry<=now+OWNER_SESSION_MS; }
