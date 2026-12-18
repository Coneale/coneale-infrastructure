# Sprint 5 owner actions

| Action | When it applies | Verification |
|---|---|---|
| Approve reviewed Oracle release in the existing private Telegram approval chat | After a CI-verified main revision is submitted through `owner_maintenance`. Check the exact SHA in the request. Approval expires after 15 minutes. | Wait for the terminal result and compare installed MCP and integration files to the reviewed release. Oracle installer records its rollback backup under `/var/backups/hermes-owner-controls.*`. |
| Grant Cloudflare Pages / Custom Domain token permission (or deploy via dashboard) | Before publishing `coneale.bchbenjamin.in` showcase and verifying `agent.bchbenjamin.in` custom domain binding. | Verify `coneale.bchbenjamin.in` serves the standalone showcase and `agent.bchbenjamin.in/mcp` returns the OAuth challenge. |
| Verify Render Custom Domain binding for `ai.bchbenjamin.in` | Before cutting over or validating `ai.bchbenjamin.in/health`. | Verify `https://ai.bchbenjamin.in/health` returns HTTP 200 instead of 403. |
| Refresh the existing ChatGPT connector or create a separate fresh registration | During account-specific OAuth acceptance. Legacy MCP URL is `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp`. Perform OAuth in each account independently. | Compare requested, selected, granted and effective scopes, then invoke a tool from the refreshed manifest. |
| Authorize Monid / InstaBox in `/pi/auth/connections` | To expose Monid and InstaBox MCP integrations beyond `box` and `beeper`. | Confirm Monid/InstaBox appear in `list_integrations` and respond to scoped reads. |
| Approve and identify an owner-only Beeper test destination and `beeper:write` scope | Before sending synthetic test messages or attachments. Authorize `beeper:write` only on the intended client. | Read back the message, verify reply linkage and download/checksum the delivered file. |
| Complete device opt-in / pairing for temporary Fedora KDE or Windows 11 laptop (`lenovo-ideapad-flex-5i` is active on Tailscale) and bring `instabox` online when needed | For real laptop enrollment, multi-worker failover, and native desktop gesture acceptance. | Verify short-lived pairing, expiry/revocation, and Observe -> Act -> Inspect desktop checks. |

Current external connector has no `beeper:write`. Legacy `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp` remains the active working ingress throughout migration.
