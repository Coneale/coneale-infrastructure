# Sprint 5 acceptance evidence

## Existing external connector

| Operation | Single sequential retry | Concurrent burst at 3 |
|---|---:|---|
| `client_capabilities` | 4,521 ms | JSON-RPC `-32603` |
| `query_context` | 3,485 ms | JSON-RPC `-32603` |
| `list_integrations` | 4,990 ms | JSON-RPC `-32603` |

The concurrency run reproduced the reported failure. The successful retries each exceeded their warm latency targets. Repeat at levels 1, 2, 4 and 8 with at least 100 mixed calls before marking production acceptance. Obtain p50, p95, p99, error rates and memory for the same measurement window.

## Controlled transport

The Streamable HTTP regression runs 128 mixed calls at concurrency levels 1, 2, 4 and 8 with synthetic authenticated clients and simulated upstreams. A separate 16-call burst checks the shared worker ceiling. The test asserts response IDs, per-request identity, expected results and a peak of eight synchronous tool workers.

Oracle runs MCP SDK 1.30.0. In that SDK, synchronous FastMCP tools execute inline. Baseline `client_capabilities` blocked on a per-call executor and two optional endpoint reads. The regression tests independent progress on the MCP event loop after offloading synchronous tools and verifies that capability discovery no longer depends on worker or provider health. The production `-32603` can still originate outside FastMCP.

## Host probes

| Route | Observation |
|---|---|
| `agent.bchbenjamin.in/mcp` | 404 `DEPLOYMENT_NOT_FOUND` served by Vercel |
| Legacy MCP | 401 with expected protected-resource challenge |
| `coneale.bchbenjamin.in/` | 303 on the initial request |
| `ai.bchbenjamin.in/` | 403 |
| `tasks.bchbenjamin.in/` | 200 |
| `bchbenjamin.in/` | 200 |

Oracle Personal AI API, MCP, OAuth and maintenance executor were active. OAuth returned `owner-controls-v8` with same-bot polling and registry readiness. These checks establish service observations. Functional approval, integration and deployment journeys require their own acceptance.
