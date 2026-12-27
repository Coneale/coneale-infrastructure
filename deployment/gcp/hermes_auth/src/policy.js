export const MCP_RESOURCE = 'https://relay-gcp.bchbenjamin.in/pi/mcp/mcp';
export const PUBLIC_SCOPES = Object.freeze([
  'context:read', 'context:write', 'nodes:read', 'files:read', 'files:write',
  'terminal:execute', 'services:manage', 'deploy:execute', 'sessions:read',
  'box:read', 'box:execute', 'beeper:read', 'beeper:write', 'integrations:read', 'integrations:write',
]);
export const RESERVED_SCOPES = Object.freeze(['nodes:admin', 'tasks:approve']);
export const OIDC_SCOPES = Object.freeze(['openid', 'offline_access', ...PUBLIC_SCOPES]);

const CHATGPT_REDIRECTS = [
  /^https:\/\/chatgpt\.com\/connector_platform_oauth_redirect$/,
  /^https:\/\/chatgpt\.com\/connector\/oauth\/[A-Za-z0-9_-]+$/,
];

export function exactRedirectAllowed(uri, additional = []) {
  if (typeof uri !== 'string' || uri.length > 2048) return false;
  const patterns = [...CHATGPT_REDIRECTS, ...additional];
  return patterns.some((pattern) => pattern instanceof RegExp ? pattern.test(uri) : uri === pattern);
}

export function filterGrantedScopes(requested) {
  const values = new Set(String(requested || '').split(/\s+/).filter(Boolean));
  if ([...values].some((scope) => RESERVED_SCOPES.includes(scope))) return null;
  return [...values].filter((scope) => OIDC_SCOPES.includes(scope)).sort();
}

export function metadataUrls(issuer, resource) {
  const origin = new URL(issuer).origin;
  const path = new URL(issuer).pathname.replace(/^\//, '');
  const resourcePath = new URL(resource).pathname.replace(/^\//, '');
  return {
    issuer,
    authorizationServerMetadata: `${origin}/.well-known/oauth-authorization-server${path ? `/${path}` : ''}`,
    openidConfiguration: `${issuer}/.well-known/openid-configuration`,
    protectedResourceMetadata: `${origin}/.well-known/oauth-protected-resource/${resourcePath}`,
  };
}

export function supportedClientIdDocument(clientId) {
  try {
    const parsed = new URL(clientId);
    return parsed.protocol === 'https:' && parsed.hostname === 'chatgpt.com'
      && /^\/oauth(?:\/[A-Za-z0-9_-]+)?\/client\.json$/.test(parsed.pathname);
  } catch { return false; }
}

export function supportedChatGptCimdClient(client) {
  if (!client || !supportedClientIdDocument(client.clientId)) return false;
  const redirects = client.redirectUris;
  if (!Array.isArray(redirects) || redirects.length === 0 || !redirects.every((uri) => exactRedirectAllowed(uri))) return false;
  return ['none', 'private_key_jwt'].includes(client.tokenEndpointAuthMethod);
}

// Form data is untrusted. Only explicit checkbox values inside the verified
// OAuth request may be granted; no hidden grant-all default.
export function selectedConsentScopes(requested, body) {
  if (!Array.isArray(requested) || body?.consent_version !== '1') throw new Error('Invalid consent selection');
  const requestedSet=new Set(requested);
  for (const [key,value] of Object.entries(body)) {
    if (key.startsWith('allow:') && (!requestedSet.has(key.slice(6)) || value !== 'yes')) throw new Error('Unexpected permission selection');
  }
  const allowed=requested.filter(scope=>scope==='openid' || body['allow:'+scope]==='yes');
  return {allowed,denied:requested.filter(scope=>!allowed.includes(scope))};
}

// First-party private AI web client: identity-only, no MCP resource access.
export const CONEALE_WEB_CLIENT_ID='coneale-web';
export const CONEALE_WEB_REDIRECT='https://ai.bchbenjamin.in/api/hermes/oidc/callback';
export function conealeWebClients(env){
 if(env.CONEALE_WEB_AUTH_ENABLED!=='1')return [];
 // Public authorization-code client: the provider requires PKCE S256 globally.
 // No shared client secret is needed or exposed to the app deployment.
 return [{client_id:CONEALE_WEB_CLIENT_ID,client_name:'Coneale private AI',token_endpoint_auth_method:'none',grant_types:['authorization_code'],response_types:['code'],redirect_uris:[CONEALE_WEB_REDIRECT]}];
}

// Optional, separately consented portfolio clients. Never reuse the worker
// audience or its introspection credentials for these applications.
export const PORTFOLIO_ORIGIN='https://admin.bchbenjamin.in';
export const PORTFOLIO_RESOURCE=PORTFOLIO_ORIGIN+'/mcp';
export const PORTFOLIO_REDIRECT=PORTFOLIO_ORIGIN+'/oauth/callback';
export const PORTFOLIO_AGENT_REDIRECT='http://127.0.0.1:53682/callback';
export const PORTFOLIO_SCOPES=Object.freeze(['portfolio:admin','portfolio:read','portfolio:edit','portfolio:publish','portfolio:resume']);
const ADMIN_SCOPES=Object.freeze(['portfolio:admin']);
const AGENT_SCOPES=Object.freeze(['portfolio:read','portfolio:edit','portfolio:resume']);
export function portfolioClients(env){
 if(env.PORTFOLIO_AUTH_ENABLED!=='1')return [];
 const keys=['PORTFOLIO_ADMIN_CLIENT_SECRET','PORTFOLIO_AGENT_CLIENT_SECRET','PORTFOLIO_INTROSPECTION_SECRET'];
 const values=keys.map(k=>env[k]);
 if(values.some(v=>typeof v!=='string'||v.length<32)||new Set(values).size!==values.length||values.includes(env.PAI_OAUTH_INTROSPECTION_SECRET))throw Error('Portfolio credentials must be independently configured');
 return [
  {client_id:'portfolio-admin',client_name:'Portfolio administration',client_secret:values[0],token_endpoint_auth_method:'client_secret_basic',grant_types:['authorization_code'],response_types:['code'],redirect_uris:[PORTFOLIO_REDIRECT]},
  {client_id:'portfolio-agent',client_name:'Coneale portfolio assistant',client_secret:values[1],application_type:'native',token_endpoint_auth_method:'client_secret_basic',grant_types:['authorization_code','refresh_token'],response_types:['code'],redirect_uris:[PORTFOLIO_AGENT_REDIRECT]},
  {client_id:'portfolio-introspection',client_secret:values[2],token_endpoint_auth_method:'client_secret_basic',grant_types:[],response_types:[],redirect_uris:[]},
 ];
}
export function resourceScopesFor(clientId,target,enabled){
 if(clientId==='coneale-web')return null;
 if(clientId==='portfolio-admin')return enabled&&target===PORTFOLIO_RESOURCE?ADMIN_SCOPES:null;
 if(clientId==='portfolio-agent')return enabled&&target===PORTFOLIO_RESOURCE?AGENT_SCOPES:null;
 if(clientId==='portfolio-introspection')return null;
 return target===MCP_RESOURCE?PUBLIC_SCOPES:null;
}
export function consentRequest(params,enabled,webEnabled=false){
 const clientId=params.client_id;
 if(clientId==='coneale-web'){
  if(!webEnabled||params.resource!==undefined)return null;
  const requested=[...new Set(String(params.scope||'').split(/\s+/).filter(Boolean))];
  if(requested.length!==1||requested[0]!=='openid')return null;
  return {target:null,scopes:['openid'],requested,oidcOnly:true};
 }
 const targets=params.resource===undefined?[MCP_RESOURCE]:Array.isArray(params.resource)?params.resource:[params.resource];
 if(targets.length!==1)return null;
 const target=targets[0],scopes=resourceScopesFor(clientId,target,enabled);
 if(!scopes)return null;
 const requested=[...new Set(String(params.scope||'').split(/\s+/).filter(Boolean))];
 if(target===MCP_RESOURCE){
  if(requested.some(s=>PORTFOLIO_SCOPES.includes(s)))return null;
  const selected=filterGrantedScopes(requested.join(' '));
  return selected?{target,scopes,requested:selected}:null;
 }
 const allowed=['openid',...(clientId==='portfolio-agent'?['offline_access']:[]),...scopes];
 if(requested.some(s=>!allowed.includes(s)))return null;
 return {target,scopes,requested:requested.sort()};
}
export function canIntrospect(clientId,token,legacyClientId,enabled){
 if(token.kind!=='AccessToken')return false;
 const audiences=Array.isArray(token.aud)?token.aud:[token.aud];
 if(audiences.length!==1)return false;
 if(clientId===legacyClientId)return audiences[0]===MCP_RESOURCE&&!['portfolio-admin','portfolio-agent','portfolio-introspection'].includes(token.clientId);
 return enabled&&clientId==='portfolio-introspection'&&audiences[0]===PORTFOLIO_RESOURCE&&token.clientId==='portfolio-agent';
}
