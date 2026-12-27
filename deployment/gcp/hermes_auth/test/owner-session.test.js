import test from 'node:test';
import assert from 'node:assert/strict';
import { OWNER_SESSION_MS, isOwnerSessionActive, ownerSessionExpiry } from '../src/owner-session.js';
test('owner console session lasts twelve hours', () => { const now=1_800_000_000_000; assert.equal(ownerSessionExpiry(now),now+OWNER_SESSION_MS); assert.equal(isOwnerSessionActive(now+OWNER_SESSION_MS,now),true); assert.equal(isOwnerSessionActive(now+OWNER_SESSION_MS+1,now),false); });
test('expired, malformed and implausibly long owner cookies are rejected', () => { const now=1_800_000_000_000; assert.equal(isOwnerSessionActive(now-1,now),false); assert.equal(isOwnerSessionActive('not-a-timestamp',now),false); assert.equal(isOwnerSessionActive(now+OWNER_SESSION_MS*2,now),false); });
