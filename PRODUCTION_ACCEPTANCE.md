# Production acceptance

Consult the [Sprint 5 evidence log](docs/sprint-5-acceptance.md) for the external connector baseline and local transport regression.

The first Sprint 5 recovery and MCP release merged via PR #59. Main commit `e0757da223491521375fb93af68d8f9fc8afff5d` passed GitHub checks and Secret Scanning. Oracle maintenance task `task_b330f9eaf165bfac7fe2e12b` was submitted for the exact release through the existing approval system. Inspect its terminal status and installed runtime independently before calling the release production verified.

Acceptance still requires distinct client grants, independent cross-client and restart tests, Beeper write and checksum verification, Pi-offline and laptop-only scenarios, actual browser and desktop observation, temporary expiry and revocation, and native Telegram continuation.
