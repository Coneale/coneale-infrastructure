# ChatGPT connector setup

Use `https://relay-gcp.bchbenjamin.in/pi/mcp/mcp` with OAuth while the proposed `https://agent.bchbenjamin.in/mcp` is being prepared. The proposed address currently returns 404.

Sign in to [ChatGPT](https://chatgpt.com/) as the specific account you intend to authorize. In Settings, open the Apps or connectors management surface offered for that account. Where creating a custom MCP connector is available, register the current URL and select OAuth. Review the requested scopes and select only those needed. For a restricted test, use a separate registration and choose read scopes appropriate to the test. Request `beeper:write` only for a client approved to send. The server's published scope list is available from the [protected resource metadata](https://relay-gcp.bchbenjamin.in/.well-known/oauth-protected-resource/pi/mcp/mcp).

For an existing client, use the available connector refresh control and compare the observed tool list with `client_capabilities`. If the manifest still exposes the old subset, create a separate fresh registration before retiring the old one. Account and workspace policy determine which management controls appear.

Verify an actual call to a newly discovered tool, grant continuity, and a harmless memory lookup. Run messaging only into an owner-approved target and desktop interaction only in a locally approved session. Revoke a failed test registration using the Coneale grant management screen.
