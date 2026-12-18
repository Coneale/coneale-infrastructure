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

## Oracle release and external retest

Maintenance task `task_b330f9eaf165bfac7fe2e12b` completed with exit code 0. Oracle MCP server and integration module SHA-256 checks matched main release `e0757da223491521375fb93af68d8f9fc8afff5d`. API, MCP and OAuth services were active with zero systemd restarts in the verification sample. Immediately after installation the service memory peaks were 56.7 MiB API, 51.9 MiB MCP and 84.0 MiB OAuth.

The post-release run had 128 successful calls and zero errors. All 44 capability calls reported `not_checked` for optional health lookup, exercising the installed change. Timings are milliseconds.

| Concurrency | Capabilities p50/p95/p99 | Context p50/p95/p99 | Integrations p50/p95/p99 |
|---:|---:|---:|---:|
| 1 | 1647 / 7318 / 7318 | 1942 / 3704 / 3704 | 1513 / 2315 / 2315 |
| 2 | 1501 / 1846 / 1846 | 1587 / 2634 / 2634 | 1570 / 2793 / 2793 |
| 4 | 1759 / 2474 / 2474 | 1956 / 2760 / 2760 | 1761 / 3222 / 3222 |
| 8 | 2191 / 2782 / 2782 | 2379 / 2752 / 2752 | 2059 / 2644 / 2644 |

Capabilities met the p95 target at concurrency 2 only. Context and integration reads remained above p95 targets. The production source of the original intermittent JSON-RPC error remains unconfirmed.

## Worker placement and browser fixture

When both Pi and Instabox are eligible, the new automatic browser-session test chooses the candidate ranked by existing worker placement policy. In the synthetic matrix, this is Instabox. With Pi offline, portable work still targets Instabox and an explicitly pinned Pi task still rejects fallback. A study workload rejects an otherwise online worker when it has no study runtime capability. The verified legacy Pi study installation remains eligible when online.

A local Chrome run exercised the fixture form, synthetic upload, download, drag and drop, secondary tab, secondary window, dynamic update and zoom slider. It establishes the fixture behavior. Real device gesture support and MCP-mediated UI actions need device-specific acceptance.

Oracle journal summaries from the post-release measurement window showed MCP tool p95 of 9.5 ms for capabilities, 514.8 ms for context, and 293.5 ms for integration listing. Authentication p95 was 103.2 ms across 570 events, with a 3.44 s maximum. This narrows the latency investigation to phases outside the timed tool bodies and a smaller set of slow authentication events. The same service sample showed peaks of 55.0 MiB MCP, 93.8 MiB API and 84.0 MiB OAuth.

## Beeper executor rollout

Maintenance task `task_accacffe7b1c338efeefee88` completed with exit code 0. A direct check over Oracle's existing private management path confirmed the installed executor SHA-256 matched the file at `e0757da223491521375fb93af68d8f9fc8afff5d`. After installation, external account and chat list reads succeeded in 4,586 ms and 3,406 ms. The synthetic search returned a declared partial response with a timeout reason in 7,524 ms. Production writes, replies, and attachment integrity still require separate acceptance.

## Consolidated Oracle release

PR #63 merged as `1592ca1c2a85e76efae3a55b48824fb072ec6ccc`. GitHub CI and Secret Scanning passed. Maintenance task `task_f519b5d4e426b935be8a1b1b` completed with exit code 0. Oracle services were active and the installed server SHA-256 matched the reviewed source. An external capability call returned schema fingerprint `f4fdca84842d035e3c045ad542dcd5e7fd2686db447adfee7f92275e13c84ba0`. The server reported 51 registered and advertised tools, 49 scope-permitted tools and 12 granted scopes. It reported the external manifest as unknown. One concurrent request saw an external ChatGPT transport error and succeeded on sequential retry in 1,669 ms.

The existing external client queried the owner-shared checkpoint and read the same document after the Oracle restart. This verifies same-client restart continuity. The private workflow method and complementary cross-client acceptance are still outstanding.

## Device and academic acceptance

| Device or environment | Browser | Desktop | Live evidence |
|---|---|---|---|
| Raspberry Pi | Worker advertised availability | Worker advertised availability | A portable MCP smoke task selected Pi and returned its expected marker with exit 0. |
| Instabox worker | Offline in sampled registry | Offline in sampled registry | Pi-offline placement exercised against simulated Instabox availability. |
| Fedora KDE laptop | Enrollment pending | Enrollment pending | Temporary authorization and expiry unverified. |
| Windows 11 laptop | Enrollment pending | Enrollment pending | Windows CI passed. Local enrollment and full desktop control unverified. |
| Local Chrome fixture | Forms, files, drag/drop, windows and tabs worked in local QA | Native gestures unverified | Fixture and zoom control exercised through Playwright. |

Native touch, pinch, long press, multi-monitor mapping and scaling still require Observe → Act → Inspect on the enrolled device. The Oracle native gateway was active and 29 shared skill files were present. The existing study methodology document was retrieved through authenticated Drive. The CI study acceptance used synthetic sources. A real academic package, independent semantic review and Telegram-originated completion were not verified.
