# Browser control setup

The existing **Coneale Browser Bridge** is an unpacked Manifest V3 extension at `extensions/coneale-browser-bridge`. Open `chrome://extensions` or `edge://extensions`, enable **Developer mode**, select **Load unpacked**, then choose that directory from the reviewed checkout. It requests active-tab, tabs, local storage, and alarms permissions with declared loopback and Coneale host access.

Open a synthetic fixture tab, select **Authorize current tab**, choose the offered duration and verify the local **ON** badge. Use **Disconnect & Revoke** to clear the local session and badge. The current extension stores the grant locally. Verify a separate central browser session and a successful observe, act, and inspect sequence before counting remote browser control.

The existing worker-based browser control uses the authorized browser profile and helper on the selected device. Follow the [worker browser control runbook](docs/deployment/browser-control.md) for that route.
