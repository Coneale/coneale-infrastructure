import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  conealeWebClients,
  resourceScopesFor,
  consentRequest,
  CONEALE_WEB_REDIRECT,
  MCP_RESOURCE
} from '../src/policy.js'
import { consentBody, renderInteraction } from '../src/interaction-ui.js'

test('Coneale web OAuth client is opt-in and has an exact callback', () => {
  assert.deepEqual(conealeWebClients({}), [])
  const clients = conealeWebClients({ CONEALE_WEB_AUTH_ENABLED: '1' })
  assert.equal(clients.length, 1)
  assert.equal(clients[0].client_id, 'coneale-web')
  assert.equal(clients[0].token_endpoint_auth_method, 'none')
  assert.equal('client_secret' in clients[0], false)
  assert.deepEqual(clients[0].grant_types, ['authorization_code'])
  assert.deepEqual(clients[0].redirect_uris, [CONEALE_WEB_REDIRECT])
})

test('Coneale web client receives identity-only consent and no resource scopes', () => {
  assert.equal(resourceScopesFor('coneale-web', MCP_RESOURCE, true), null)
  assert.deepEqual(consentRequest({ client_id: 'coneale-web', scope: 'openid' }, false, true), {
    target: null, scopes: ['openid'], requested: ['openid'], oidcOnly: true
  })
  assert.equal(consentRequest({ client_id: 'coneale-web', scope: 'openid' }, false, false), null)
  assert.equal(consentRequest({ client_id: 'coneale-web', scope: 'openid context:read' }, false, true), null)
  assert.equal(consentRequest({ client_id: 'coneale-web', scope: 'openid', resource: MCP_RESOURCE }, false, true), null)
  assert.equal(consentRequest({ client_id: 'coneale-web', scope: 'openid offline_access' }, false, true), null)
})

test('Coneale consent page and CSP permit only the exact private app callback', () => {
  const html = consentBody('interaction-id', 'Coneale private AI', ['openid'], { clientId: 'coneale-web' })
  assert.match(html, /only your account identifier/i)
  assert.doesNotMatch(html, /terminal:execute|files:write|duration/i)
  const rendered = renderInteraction({ title: 'Authorize access', subtitle: '', body: html, clientId: 'coneale-web' })
  assert.match(rendered.policy, /form-action 'self' https:\/\/ai\.bchbenjamin\.in\/api\/hermes\/oidc\/callback/)
})
