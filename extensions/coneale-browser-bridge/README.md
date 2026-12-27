# Coneale Browser Bridge Extension

Consent-based Chrome / Microsoft Edge Manifest V3 extension for explicit, tab-scoped browser session connection with Coneale.

## Security Boundaries
- Requires explicit owner click (`Authorize current tab`) and visible `ON` badge (`#0075ff`).
- Does NOT request `cookies` or `<all_urls>` background scraping permissions.
- Enforces automatic session expiry (15m / 1h / 4h) and single-click `Disconnect & Revoke`.

## Installation (Chrome / Edge)
1. Open `chrome://extensions` or `edge://extensions`.
2. Enable **Developer mode**.
3. Click **Load unpacked** and select `extensions/coneale-browser-bridge`.
