# Security policy — public Agent Trader edition

## Release status and maintenance

| Release | Status |
| --- | --- |
| v1.8.12.14 | Latest published public source snapshot; previous paper-trading baseline. |
| Earlier releases | Historical references only, with no promised security maintenance window. |
| v1.8.12.15–.17 and Data Integrity Hotfix 1 | Later documented development history, not public code or installers. Do not assume that their fixes are in .14. |

Refer to the release actually installed; no promise is made that a public release receives every private fix. Contact the owner about authorized updates and private vulnerability reports. Current application scope is simulated trading and research.

## Execution and data safety

- Documented releases are paper-only (`TRADING_MODE=SIMULATED`); there is no broker order-placement, replacement or cancellation path in the authorized Agent Trader builds. Live execution is locked, and migration enforces `ENABLE_LIVE_TRADING=false`. Real orders are outside the scope of this repository's current trading validation.
- Use only the owner's authorized Schwab market-data credentials; normal realtime startup from .14 refuses accidental MockBroker use. Explicit mock/developer tests are isolated from normal operation.
- Data gate and risk checks are designed to block new entries on unusable, insufficient, stale, disconnected or halted market data; freshness, spread, crossed/invalid quotes, and malformed/non-finite input are checked in tested paths. These controls are defensive measures, not a claim that every failure mode is impossible.
- Position defense uses recovery/degradation hysteresis, valid held-option quotes and bounded protection rather than inventing executable fills when data disappears. Manual emergency controls are distinct from transient data-health status; verify the position state explicitly. Simulated results cannot be treated as live account executions.
- A local process lock is intended to prevent duplicate Schwab Streamer instances. Stop the engine and collectors before updating/maintenance; closing a browser does not stop the engine.

## Credentials and local state

- Keep the user's own Schwab app ID, client secret, OAuth access and refresh tokens, authorization codes, account identifiers and hashes in local configuration and the designated token directory. Never send these via email, issues, chat, screenshots, command output, URLs or repositories.
- The token lifecycle check is metadata-only; persistent sessions load tokens non-interactively. Reauthorize through the explicit maintenance command/dashboard action after stopping or coordinating the engine. Read-only quote verification validates the replacement; failed renewal attempts retain/restore prior token state where supported. Invalid or revoked credentials require reauthorization.
- `.env`, Streamlit secrets, local profiles, tokens, journals including SQLite sidecars, snapshots, runtime JSON, logs, generated exports, password/recovery keys and user-specific settings must not enter version control or packages. Publish only sanitized fixtures and defaults; an example environment must have blank secrets.
- Repository hygiene, .gitignore, manifest checks, review and tests are defense in depth. Inspect each proposed artifact for credentials, financial records, account identifiers, private data and bundled backups before publishing. No guarantee is made that a prior historical revision has never contained sensitive material. If exposure is suspected, stop sharing, revoke/rotate affected credentials with the provider, and contact the owner privately. Do not simply delete the current file and assume the prior Git history is clean.

## Network and remote monitoring

- The local Remote Console and Streamlit dashboard bind to localhost (`127.0.0.1`) by default. Do not bind them to public interfaces or expose them through port forwarding or public Tailscale Funnel.
- Optional iPhone access uses private Tailscale Serve HTTPS. Tailnet membership and access controls determine who can reach the console; restrict access to the minimum trusted users/devices. Treat dashboard histories and network state as private. The mobile console is monitoring-only, not a broker-order interface.
- Historical hardening in v1.8.1 included allow-listed mobile web assets, path-traversal rejection and response security headers (CSP, frame-denial, referrer and MIME-sniffing controls); numeric ingestion and risk validation received adversarial regression checks. These measures are not an independent penetration test.

## Release and maintenance hygiene

- Review source and manifest/checksums before installation, prefer the exact version's approved ZIP/commit and verify documented compatibility. Reject unexpected code checksums instead of forcing an update. Stop bots, preserve the complete local installation and recoverable copies of all journals, then restart and confirm SIMULATED/provider/data state.
- v1.8.12.8 introduced compressed journal evidence and migration, .9–.12 refined recovery gates/compaction/startup, .13 restored evidence instrumentation, and .14 fixed provider selection. Existing old migration paths are historical, not equivalent to the newer checksum-guarded in-place updater.
- v1.8.12.15 separates independent paper variants into local journals; .16 introduces opt-in encrypted snapshots and restore facilities. Data Integrity Hotfix 1 and .17 preserve compressed evidence and expose recovery status, and provide read-only four-trader exports. .17's update does not migrate journals or alter configuration; lost evidence is not reconstructed. These later features apply only to builds that actually contain them.
- Keep backup images and recovery keys separate, use trusted storage, verify temporary restores before relying on backups, and confirm that any configured sync finished. Encryption and an integrity check do not guarantee recoverability; preserve independent copies and do not share a recovery key with a backup.
- Use scoped development tests; never run security tests against actual brokerage accounts or shared systems without authorization. No full external security audit or live broker certification is claimed.

## Responsible vulnerability reporting

If you find a security flaw, contact the repository owner through an existing private communication channel. If GitHub shows an enabled **Report a vulnerability** option under Security, you may use that private channel instead. Private vulnerability reporting is a separate repository setting; this policy does not assert it is enabled. Do not publish operational exploit details, credentials, account data, real trade records or private logs in public issues.

Include the affected version and commit, component, whether this is public/private code, impact, prerequisites, minimal reproducible steps in a local paper/mock fixture, and suggested mitigation if known. Redact all secrets and user records. For a suspected active credential/data exposure, first stop affected services where safe, revoke/rotate credentials with the provider, and notify the owner. The owner can coordinate triage, remediation, regression tests and safe disclosure; no guaranteed response or patch SLA is stated.

## Security reference

[GitHub guidance for security policies and private vulnerability reports](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately). For version-specific changes consult [CHANGELOG.md](CHANGELOG.md) and the corresponding release source. Do not mistake a successful test suite or a public repository for a security guarantee.
