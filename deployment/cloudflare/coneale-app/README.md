# Legacy Coneale proxy Worker

This folder preserves the earlier lightweight `/pi` and `/v1` proxy Worker for rollback/reference only. It is **not** the source of truth for the private `ai.bchbenjamin.in` application and must not be deployed as `coneale-app`. Its Wrangler name is deliberately `coneale-app-legacy` to prevent accidentally overwriting the OpenNext app Worker.

The private full-stack application now lives in the `coneale-web` repository and uses `worker.ts` plus `wrangler.jsonc`, deploying as the existing Worker name `coneale-app`. It authenticates users through the central GCP issuer at `relay-gcp.bchbenjamin.in`; it reaches Hermes through the restricted `/hermes-api` path on `coneale-origin.bchbenjamin.in`.
