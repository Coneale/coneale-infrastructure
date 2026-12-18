# Coneale public showcase

This static site uses three local frontend files. Serve this directory with any static server. It has no build step, sign-in, connection to the private control plane, or production data dependency.

For Cloudflare Pages, the project root and output directory are both `apps/coneale-showcase` relative to the repository if the root is left at the repository root. Leave the build command empty, select no framework preset, and validate the provider-generated preview before attaching the public hostname. Keep the existing hostname binding online until the standalone preview has passed visual and interaction acceptance.
