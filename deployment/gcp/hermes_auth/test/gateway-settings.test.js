import test from 'node:test';
import assert from 'node:assert/strict';
import {renderGatewaySettings} from '../src/gateway-settings.js';
test('Gateway is a Settings component and does not invent deployment status',()=>{
 const html=renderGatewaySettings(null);
 assert.match(html,/Coneale Gateway/);assert.match(html,/Settings/);assert.match(html,/No installed release reported/);
 assert.match(html,/unavailable/);assert.match(html,/Not tested by this status page/);
 assert.doesNotMatch(html,/Render|Cutover awaits explicit owner authorization/);
});
test('Gateway status escapes reported runtime metadata',()=>{
 const html=renderGatewaySettings({health:'responding',installed_release:{source_revision:'<fixture>',upstream_version:'<unsafe>'}});
 assert.match(html,/&lt;fixture&gt;/);assert.doesNotMatch(html,/<unsafe>/);
});
