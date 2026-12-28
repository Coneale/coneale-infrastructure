# Coneale owner MCP administration

The owner-authenticated registry is served by the existing OAuth service at
https://relay-gcp.bchbenjamin.in/pi/auth/connections. Sign in through the existing
session manager. The first release supports remote public HTTPS Streamable HTTP
MCP servers (no authentication or optional bearer token), explicit read-only
tool selection, and an exact Coneale client identity. Obtain the client ID from
client_capabilities. Tokens and configuration are encrypted using a dedicated
Oracle-local key. The loopback broker uses a distinct random credential.
No model inference, no global tool forwarding, no new public broker port,
no local/private URL, no upstream OAuth or write-tool delegation.

Use Discover tools, review upstream and tool descriptions, then Save reviewed
connection. The provider's readOnlyHint is not a security guarantee; select only
trusted providers and operations. Tool schema/description changes require owner
review. The existing list_integrations and read_integration routes expose selected
tools to only the designated authenticated client with context:read. No change
to the ChatGPT OAuth issuer, resource URI or independent Telegram approvals.
Refresh the ChatGPT connector if it has a stale tool inventory. Removing a
connection prevents subsequent calls, but cannot undo a call already in flight.

## Domain deployment

The fixed Cloudflare Worker at deployment/cloudflare/coneale-admin/worker.mjs
proxies only the owner session and connection pages; it does not proxy the MCP
endpoint, OAuth metadata or private broker. The public OAuth issuer remains
unchanged. Publish the Worker under a preview hostname for code inspection,
then assign only coneale.bchbenjamin.in after the approved Oracle release is
healthy and the origin connection page works. Replace only that hostname's
obsolete Vercel record if Cloudflare requires it; record its old value first.
Do not change relay-gcp or ai subdomains. Validate unauthenticated root redirects,
session login, CSRF, secure cookies, authenticated discovery and call with a
non-sensitive public fixture. Owner must perform login if requested. Do not
claim full deployment before actual browser/domain checks.

### Native Hermes destination
The connection form offers native Hermes identities with an active local
credential carrying context:read. Select the intended native identity;
the registry remains bound to that exact client and reviewed read-only tools.
Native Hermes discovers saved connectors through list_integrations and
uses read_integration. This does not install an arbitrary native MCP process
or support upstream OAuth/write tools. Clients with cached tool lists can
use query_context and read_context_document for owner-soul and shared-skill IDs.
Automated control-plane updates preserve ProtectHome; native profile
installation is a separate owner-user operation.

### Direct native MCP administration (staged, not deployed)

The separate Native Hermes panel creates managed remote HTTPS connectors in
the native profile. The existing shared registry is unchanged and stays
read-only. Native entries start disabled with an empty exact-name allowlist.
Choose anonymous, bearer, or provider OAuth; authorization uses Hermes' own
OAuth worker and callback-state handling, not Coneale OAuth as a substitute.
Discover tools, select read-only and write-capable tools separately, confirm
write access, then enable. The native configuration uses untrusted trust mode
and disables sampling, elicitation, resources, prompts and event subscriptions.
Hermes' existing approval policy applies to write-capable calls. Provider
annotations are not guarantees of safety; only connect trusted providers.

The local bridge listens on a filesystem-protected Unix socket, not a public
port. Only the existing owner-authenticated form can submit management actions.
The callback is the exact managed-name route, with native flow-state validation.
The bridge cannot manage arbitrary existing MCP entries, shell commands,
local servers or other profiles. Changes take effect in subsequent native
sessions; disabling/removal does not cancel already running calls.

Deployment is a separate decision. The reviewed control-plane installer copies
the JS/Python sources. The owner must separately review/install the included
coneale-native-mcp-admin.service on Oracle and publish the reviewed admin
Cloudflare Worker callback route. No need to expose the upstream Hermes
dashboard or relax the maintenance executor sandbox. Verify installed native
runtime imports, profile path, socket owner/group/mode, approval policy and
authenticated browser flow before enabling a real connector. Stop and review
if the native runtime is incompatible. Removal clears local connector auth;
provider-side grant revocation is separate. OAuth providers requiring manually
registered clients or unsupported consent flows may require provider-specific
setup. Native runtime egress follows Hermes' own transport policy, not the
shared registry's DNS-pinned broker; public endpoint DNS validation is an
enrollment/probe check, not a persistent network isolation guarantee.

## Review13 device administration

The owner console Nodes page distinguishes execution-worker enrollment from SSH-only
policy registrations. See [node-lifecycle.md](node-lifecycle.md) for the distinct
revoke/removal actions, exact confirmation and protected-node checks, and
[ssh-execution.md](ssh-execution.md) for reviewed-target promotion. These management
APIs require nodes:admin; external clients cannot self-grant it. Forms retain existing
owner session and CSRF enforcement. Enrollment access state is separate from heartbeat
availability. A saved policy, browser consent or successful HTTP response is never
presented as proof of an executed command, enrolled worker or live graphical session.
