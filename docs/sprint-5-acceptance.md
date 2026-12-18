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

## Pre-release external benchmark

128 successful connector calls with zero errors after the initial intermittent failure. Timings are milliseconds and percentiles are nearest rank within each group. The timings include the external connector.

| Concurrency | Capabilities p50/p95/p99 | Context p50/p95/p99 | Integrations p50/p95/p99 |
|---:|---:|---:|---:|
| 1 | 1433 / 2878 / 2878 | 1523 / 2697 / 2697 | 1705 / 4151 / 4151 |
| 2 | 1858 / 6284 / 6284 | 1679 / 6160 / 6160 | 1340 / 2247 / 2247 |
| 4 | 1952 / 2762 / 2762 | 1820 / 2727 / 2727 | 2118 / 2404 / 2404 |
| 8 | 2687 / 4478 / 4478 | 2595 / 4698 / 4698 | 2568 / 4417 / 4417 |

All measured p95 values exceeded the respective targets. Oracle service memory showed a 100.9 MiB MCP peak, a 68.9 MiB API peak and an 86.8 MiB OAuth peak since the respective services started. These peaks do not establish memory consumption for this benchmark window alone.

Beeper external reads returned accounts in 3,688 ms, the first two-chat page in 4,934 ms, the next cursor page in 7,799 ms, and the empty synthetic chat search in 10,476 ms. Write and file-transfer acceptance still require the separately approved scope and destination.

## Public showcase preview

Local Chrome exercised 360, 390, 768, 1280 and 1440 pixel widths in light and dark modes. Checked keyboard activation, demo progression and replay, reduced motion, horizontal overflow and zero remote requests. Inspected desktop and mobile captures. The public preview is independent of live private services. Cloudflare Pages project and hostname acceptance remain pending.
