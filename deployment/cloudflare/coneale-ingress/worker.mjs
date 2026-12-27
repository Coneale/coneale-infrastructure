const PUBLIC_HOST = 'relay-gcp.bchbenjamin.in';
const PRIVATE_ORIGIN = 'https://coneale-origin.bchbenjamin.in';
const EXACT_PATHS = new Set([
  '/.well-known/oauth-authorization-server/pi',
  '/.well-known/oauth-protected-resource/pi/mcp/mcp',
]);
const METHODS = new Set(['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']);

function unavailable(status = 404) {
  return new Response('Request unavailable', {
    status,
    headers: {
      'cache-control': 'no-store',
      'content-type': 'text/plain; charset=utf-8',
      'x-content-type-options': 'nosniff',
    },
  });
}

function allowedPath(path) {
  if (path === '/pi/token/introspection') return false;
  return path === '/pi' || path.startsWith('/pi/') || EXACT_PATHS.has(path);
}

export async function handle(request, upstreamFetch = fetch, origin = PRIVATE_ORIGIN) {
  const incoming = new URL(request.url);
  if (incoming.protocol !== 'https:' || incoming.hostname !== PUBLIC_HOST) return unavailable();
  if (!allowedPath(incoming.pathname) || !METHODS.has(request.method)) return unavailable();

  const upstream = new URL(origin);
  if (upstream.protocol !== 'https:' || upstream.username || upstream.password || upstream.pathname !== '/') {
    return unavailable(500);
  }
  upstream.pathname = incoming.pathname;
  upstream.search = incoming.search;

  const headers = new Headers(request.headers);
  headers.delete('host');
  headers.set('x-forwarded-host', PUBLIC_HOST);
  headers.set('x-forwarded-proto', 'https');
  const clientIp = request.headers.get('cf-connecting-ip');
  if (clientIp) headers.set('x-forwarded-for', clientIp);

  try {
    const response = await upstreamFetch(new Request(upstream, {
      method: request.method,
      headers,
      body: ['GET', 'HEAD'].includes(request.method) ? undefined : request.body,
      cache: 'no-store',
      redirect: 'manual',
      // Preserve streaming MCP/SSE semantics; do not buffer response bodies.
      duplex: 'half',
    }));
    const responseHeaders = new Headers(response.headers);
    responseHeaders.set('cache-control', 'no-store');
    responseHeaders.set('x-content-type-options', 'nosniff');
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers: responseHeaders,
    });
  } catch {
    return unavailable(502);
  }
}

export default { fetch: (request) => handle(request) };
