# Security and Execution Boundary

- v1.8.12.2 is **SIMULATED only** and contains no broker order-placement, replacement, or cancellation methods.
- Schwab credentials and OAuth tokens stay in the local `.env` and `data/tokens` paths and are excluded from release ZIPs.
- The engine uses one local lock to prevent duplicate Streamer processes.
- New entries are blocked on delayed, stale, disconnected, halted, or insufficient data.
- Bearer tokens must never be logged, placed in URLs, committed, or shared.
- Token lifecycle checks read only schwab-py metadata and never render access or refresh token values.
- The persistent engine uses non-interactive token loading; browser authorization is limited to the explicit `REAUTHORIZE_SCHWAB.command` maintenance flow.
- Re-authorization refuses to run while the real-time engine is active and restores the prior token if replacement fails.
- `ENABLE_LIVE_TRADING=false` is forced during migration.
- The local Cockpit and Streamlit servers remain bound to `127.0.0.1`.
- Optional iPhone access uses Tailscale Serve, which proxies localhost over private tailnet-only HTTPS.
- Tailscale Funnel/public internet exposure is not used or configured by this release.
- Anyone authorized into the same tailnet may be able to reach the remote dashboards unless Tailscale ACLs restrict them.
- The release builder excludes `.env`, token files, databases, logs, runtime state, virtual environments, and Python caches.

## v1.8.1 hardening additions

- All external numeric market-data ingestion rejects non-finite values before scoring, risk evaluation or storage.
- Option-chain parsing fails closed for malformed map/list structures instead of raising into the realtime loop.
- Risk validation rejects crossed, nonpositive and non-finite option quotes.
- The mobile console serves only allow-listed assets, rejects path traversal and emits CSP, frame-denial, referrer and MIME-sniffing protections.
- These checks are defensive QA and are not a substitute for an independent penetration test of Schwab, Tailscale, macOS or the user's network.
