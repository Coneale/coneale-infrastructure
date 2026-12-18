# Beeper setup

Use a client registered through the supported Coneale OAuth flow. Check for `beeper:read` and grant `beeper:write` only when approved. Keep any separate Coneale Tasks connection read-only. Discover the Beeper integration before invoking its approved actions.

Use an approved self-chat. Send unique synthetic text, read it back, reply to its message ID, and verify the returned reply relationship. For file acceptance use synthetic files and compare SHA-256 after download. Send and transfer evidence stays owner-scoped.

The supported production route uses the dedicated Beeper VM's authenticated CLI profile over Oracle's restricted connection. Preserve profile state during executor upgrades. If a write times out after submission, look for the outcome before retrying and reuse the same idempotency key where supported. Separate Beeper executor installation requires its own maintenance action and acceptance.
