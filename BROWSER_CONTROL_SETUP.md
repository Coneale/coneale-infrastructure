# Browser control setup

The existing **Coneale Browser Bridge** is an unpacked Manifest V3 extension at `extensions/coneale-browser-bridge`. Open `chrome://extensions` or `edge://extensions`, enable **Developer mode**, select **Load unpacked**, then choose that directory from the reviewed checkout. It requests active-tab, tabs, local storage, and alarms permissions with declared loopback and Coneale host access.

Open a synthetic fixture tab, select **Authorize current tab**, choose the offered duration and verify the local **ON** badge. Use **Disconnect & Revoke** to clear the local session and badge. The current extension stores the grant locally. Verify a separate central browser session and a successful observe, act, and inspect sequence before counting remote browser control.

The existing worker-based browser control uses the authorized browser profile and helper on the selected device. Follow the [worker browser control runbook](docs/deployment/browser-control.md) for that route.

For harmless acceptance, serve `tests/fixtures` from an enrolled worker on loopback, for example `python3 -m http.server 8767 --bind 127.0.0.1 --directory tests/fixtures`. Open `http://127.0.0.1:8767/browser-desktop.html` on the selected device. The page includes a form, nested scroll areas, synthetic upload and download, drag and drop, a zoom canvas, a gesture-event readout, and separate tab and window actions. Record the actual observed result for each action. The canvas slider can verify zoom controls independently of native pinch support.
