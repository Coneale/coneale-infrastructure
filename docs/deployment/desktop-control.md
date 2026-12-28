# Native Pi graphical control and add-on discovery

Verified on pi5, 2026-12-01: Raspberry Pi OS Labwc/Wayland, one 1440x900
unrotated 1x output, existing computer-use-linux MCP. Its remote desktop
portal path fails because Labwc does not offer RemoteDesktop; screenshot
through that MCP fails in the remote task sandbox on a read-only capture lock.
The installed owner-local controller combines computer-use-linux window
discovery, focus and accessibility; grim + existing system Python Pillow
for bounded JPEG screenshots; and native Wayland input from
[wayland-mcp](https://github.com/alex-oleshkevich/wayland-mcp).

Pinned Wayland MCP v0.5.2 Linux ARM64 archive SHA-256
639620606b79477a15a758fe9d747368b55812ddde97f1daf8ce165ecf77f6f5,
binary ~/.local/bin/wayland-mcp. Downloaded release, verified archive digest,
extracted only the binary. Doctor confirmed screencopy, virtual pointer,
virtual keyboard, layer shell, data control and AT-SPI; no portal remote
desktop. No new daemon, privilege, package install, clipboard/recording
tool exposure, or external port. The controller uses the existing owner
execution identity and fixed upstream paths/arguments. On Labwc, starting the
computer-use-linux enumeration path before sending virtual seat input could
restore Chrome as the active surface. For native input, the controller now
activates the exact requested window, requires the backend's fresh
`exact_window_focused` confirmation, closes that MCP process, and only then
sends the requested action over wlroots virtual input. It never retries an
action after dispatch.

Controller ~/.local/bin/hermes-desktop, with the Coneale compatibility
command ~/.local/bin/coneale-desktop installed by
`deployment/install/install-coneale-command-aliases.sh`; source
integrations/desktop/controller.py. The MCP launcher prefers the Coneale
alias and falls back to the legacy helper name without replacing either.
Live acceptance: window listing, bounded screenshot, exact window focus,
Wayland keyboard input into a temporary terminal fixture and verified
temporary file creation. Full click/drag/accessibility and real LinkedIn
extension workflows remain unaccepted. Shared desktop seat: never
interfere with owner or concurrent agents. Require unique exact focused
window title for native input; inspect fresh screenshot before acting.
Currently input refuses scaled, rotated and multi-output layouts. Screenshots
include original and returned dimensions; transform displayed image pixels
to capture pixels. Native input never retries a failed portal action.
No claim of comprehensive desktop parity, remote client image rendering,
or safe simultaneous desktop sessions.

Until external service deployment, use existing owner-authorized exec:

    ~/.local/bin/hermes-desktop windows '{}'
    ~/.local/bin/hermes-desktop screenshot '{}'
    ~/.local/bin/hermes-desktop focus '{"window_title":"EXACT WINDOW TITLE"}'
    ~/.local/bin/hermes-desktop click '{"window_title":"EXACT WINDOW TITLE","x":320,"y":131}'

Coordinates above are examples, not instructions to click an unseen screen.
Use the current screenshot and title; never guess.

## Cloud clients

MCP source registers desktop_action(node_id, action, arguments) and
desktop_result(task_id). Both that tool and get_task return actual MCP
ImageContent for a verified completed desktop screenshot, rather than putting
base64 in text; node task access checks remain enforced. The public endpoint
initialized and returned 24 tools in a live test on 2026-12-04. The currently
connected ChatGPT tool wrapper still exposes a smaller cached set; refresh its
schema before assuming every public MCP tool is available in that wrapper.
discover_addons(query) searches the reviewed scoped capability catalog and
returns exact invocation routes. client_capabilities advertises discovery;
initialization instructions require relevant add-ons before ad hoc shell
automation. Skills are loaded on demand, not in bulk. The catalog records
source/live distinctions; it is not a live probe. Existing scopes, approval
rules and credentials are unchanged. This is not unrestricted automatic
forwarding of every tool from every native MCP server.

Run locally as authorized owner:

    cd ~/personal-ai-infrastructure
    git pull --ff-only origin main
    sudo bash deployment/install/upgrade-mcp-capabilities.sh

This focused upgrade backs up installed MCP source, installs reviewed tool,
instruction, catalog and skill files, checks registration, restarts only
the external MCP service, and checks unauthenticated rejection. Existing
API, node, OAuth, integration adapters and token files are preserved.
Beeper socket migration is separate. Production updates are applied through
the Oracle owner-maintenance deployment path after approval; do not run this
Pi-targeted installer against Oracle. Verify authenticated tools/list and
desktop_action/desktop_result after the approved upgrade.

## Alternatives reviewed

Pi Desktop Bridge (https://github.com/0xHayd3n/pi-desktop-bridge) uses SSH,
WayVNC, private sockets and MCP images; appropriate for full desktop streams,
not necessary for first native input milestone. Agent Desktop creates
separate graphical sessions, which can cost extra RAM. FastMCP Gateway
demonstrates progressive discovery; retain our existing auth architecture
rather than running an additional gateway. Other portal-based tools require
backend capabilities not available on Labwc.

Mandatory browser cleanup: record ownership of created tabs, close unused
tabs, verify closure and preserve user/other-agent windows. Do not blindly
close the existing logged-in browser. Use the interactive native desktop
only when requested and authorized.

## Execution-only worker update

The Pi helper derives its Wayland session from the owner runtime directory, not the local Hermes profile. An ambiguous session fails closed. Use `desktop_action(node_id, "screenshot", {"region_x":200,"region_y":100,"region_width":640,"region_height":400})` for a detailed crop. Map a returned image point to capture coordinates with `x = region_x + round(image_x * region_width / image_width)` and the analogous y formula; clamp to the final pixel in the crop. Use the exact focused window title and fresh screenshot for actions. The shared seat remains serialized. No local Oracle desktop execution, public VNC listener, or unbounded input replay is introduced.


## Live Pi acceptance and labwc input corrections — 2026-12-25

The Pi's owner-local controller was exercised against a disposable Chrome window:
full 1440x900 capture, exact window enumeration/focus, click, clipboard-backed text
paste, Ctrl+L/Enter/close chords, and a successful navigation to `example.com`
(HTTP 200; top-level title changed to `Example Domain`). The shared seat was
serialized and the disposable profile was removed after the test.

On labwc, use `wlrctl toplevel list/focus/find` as an exact-title focus path when
the generic window activation path cannot resolve a visible top-level. Duplicate
titles fail closed. Use `wtype` for modifier chords; the prior `wayland-mcp key`
path reported dispatch but did not reliably apply Ctrl shortcuts. Text entry uses
`wayland-mcp type_text` with clipboard paste and restores the previous clipboard.
A bounded plan focuses once before its sequence so navigation-driven title changes
do not invalidate later steps in the same plan. The upstream
`computer-use-linux` MCP remains the desktop observation/accessibility foundation.

## Review 13: verified dispatch and application results

On labwc, windows/apps enumeration uses the current compositor's wlrctl list, bounded
to 100 windows. Select the **full exact window title** it returns (including Chrome's
suffix). Focus is checked again before every plan input; a missing/ambiguous title
refuses input. Neither enumeration nor a successful subprocess exit proves that a
requested application action succeeded. Verify using a fresh screenshot/DOM state.

Native text prefers wtype virtual-keyboard Unicode input without replacing the
owner's clipboard. The previous one-shot paste backend returned dispatch success
while an actual Chrome fixture stayed empty. Fallback paste now requires explicit
consumption confirmation and is never automatically replayed after uncertainty.
Key chords use wtype where available. Mouse/scroll/drag retain the supported native
Wayland backend. Multiple/unknown displays fail rather than guessing a display.

A separate headed, credential-free local Chrome fixture verified actual enumeration,
focus, Unicode text, Tab/Enter button activation and refusal of a nonexistent window;
the screenshot was visually inspected and only the fixture process was closed. This
is Pi source-level graphical acceptance, not a production deployment or authenticated
personal-account acceptance. Keep the owner's other applications and unsaved work.
