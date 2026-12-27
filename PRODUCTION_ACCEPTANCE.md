# Production acceptance

Consult the [Sprint 5 evidence log](docs/sprint-5-acceptance.md) for the external connector baseline and local transport regression.

The first Sprint 5 recovery and MCP release merged via PR #59. Main commit `e0757da223491521375fb93af68d8f9fc8afff5d` passed GitHub checks and Secret Scanning. Oracle maintenance task `task_b330f9eaf165bfac7fe2e12b` was submitted for the exact release through the existing approval system. It completed with exit code 0, and Oracle reported the reviewed SHA and matching installed MCP file hashes. The post-release connector benchmark completed 128 read calls without error. Warm p95 still missed most targets.

Acceptance still requires distinct client grants, independent cross-client and restart tests, Beeper write and checksum verification, Pi-offline and laptop-only scenarios, actual browser and desktop observation, temporary expiry and revocation, and native Telegram continuation.

The consolidated Oracle rollout of `1592ca1c2a85e76efae3a55b48824fb072ec6ccc` completed through maintenance task `task_f519b5d4e426b935be8a1b1b`. The installed hash, external schema fingerprint and same-client memory retrieval after restart are verified. The Beeper executor was separately verified at the reviewed `e0757da223491521375fb93af68d8f9fc8afff5d` release. The public showcase and the enrolled worker-side runtime still have separate rollout paths.
