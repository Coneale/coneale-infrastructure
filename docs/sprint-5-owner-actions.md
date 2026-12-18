# Sprint 5 owner actions

| Action | When it applies | Verification |
|---|---|---|
| Approve reviewed Oracle release in the existing private Telegram approval chat | After a CI-verified main revision is submitted through `owner_maintenance`. Check the exact SHA in the request. Approval expires after 15 minutes. | Wait for the terminal result and compare installed MCP and integration files to the reviewed release. Oracle installer records its rollback backup under `/var/backups/hermes-owner-controls.*`. |
| Refresh the existing ChatGPT connector or create a separate fresh registration | During account-specific acceptance. The legacy MCP URL is `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp`. Perform OAuth in each account independently. | Compare requested, selected, granted and effective scopes, then invoke a tool from the refreshed manifest. |
| Approve and identify an owner-only Beeper test destination | Before sending synthetic test messages or attachments. Authorize `beeper:write` only on the intended client. | Read back the message, verify reply linkage and download/checksum the delivered file. |

Current external connector has no `beeper:write`. DNS target selection, dedicated hostname setup, desktop opt-in and laptop pairing are pending actual provider or device verification.
