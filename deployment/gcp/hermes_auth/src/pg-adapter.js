import { Pool } from 'pg';
import { ACTIVE_POLICY } from './grant-control.js';

let pool;
export function getPool(databaseUrl) {
  if (!databaseUrl) throw new Error('HERMES_AUTH_DATABASE_URL is required');
  return pool ??= new Pool({ connectionString: databaseUrl, ssl: { rejectUnauthorized: true }, max: 3, idleTimeoutMillis: 120000, connectionTimeoutMillis: 5000 });
}

export function createPgAdapter(databaseUrl) {
  const db = getPool(databaseUrl);
  return class PgAdapter {
    constructor(model) { this.model = model; }
    async upsert(id, payload, expiresIn) {
      const exp = Number.isFinite(expiresIn) ? new Date(Date.now() + expiresIn * 1000) : null;
      await db.query(`INSERT INTO hermes_oidc_adapter(model_id,model_name,payload,grant_id,user_code,uid,expires_at)
        VALUES($1,$2,$3::jsonb,$4,$5,$6,$7)
        ON CONFLICT(model_id) DO UPDATE SET model_name=EXCLUDED.model_name,payload=EXCLUDED.payload,grant_id=EXCLUDED.grant_id,user_code=EXCLUDED.user_code,uid=EXCLUDED.uid,expires_at=EXCLUDED.expires_at`,
      [id, this.model, JSON.stringify(payload), payload.grantId || null, payload.userCode || null, payload.uid || null, exp]);
    }
    async find(id) {
      const { rows } = await db.query(`SELECT t.payload FROM hermes_oidc_adapter t WHERE t.model_id=$1 AND (t.expires_at IS NULL OR t.expires_at>now()) AND ${ACTIVE_POLICY}`, [id]);
      return rows[0]?.payload || undefined;
    }
    async findByUid(uid) { return this.#findBy('uid', uid); }
    async findByUserCode(userCode) { return this.#findBy('user_code', userCode); }
    async #findBy(column, value) {
      if (!['uid', 'user_code'].includes(column)) throw new Error('Invalid adapter lookup');
      const { rows } = await db.query(`SELECT t.payload FROM hermes_oidc_adapter t WHERE t.${column}=$1 AND (t.expires_at IS NULL OR t.expires_at>now()) AND ${ACTIVE_POLICY}`, [value]);
      return rows[0]?.payload || undefined;
    }
    async consume(id) {
      await db.query(`UPDATE hermes_oidc_adapter SET payload=jsonb_set(payload,'{consumed}',to_jsonb(floor(extract(epoch FROM now()))::bigint)) WHERE model_id=$1`, [id]);
    }
    async destroy(id) { await db.query('DELETE FROM hermes_oidc_adapter WHERE model_id=$1', [id]); }
    async revokeByGrantId(grantId) {
      await db.query("DELETE FROM hermes_oidc_adapter WHERE grant_id=$1 AND model_name IN ('AccessToken','RefreshToken','AuthorizationCode','DeviceCode','BackchannelAuthenticationRequest')", [grantId]);
    }
    async consumeByGrantId(grantId) {
      await db.query("UPDATE hermes_oidc_adapter SET payload=jsonb_set(payload,'{consumed}',to_jsonb(floor(extract(epoch FROM now()))::bigint)) WHERE grant_id=$1", [grantId]);
    }
  };
}

export async function audit(db, event, ownerId, clientId, outcome, requestId) {
  await db.query('INSERT INTO hermes_oauth_audit(event,owner_id,client_id,outcome,request_id) VALUES($1,$2,$3,$4,$5)', [event, ownerId || null, clientId || null, outcome, requestId || null]);
}
