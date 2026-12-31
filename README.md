# Latino Market Club — Agent Trader (public edition)

**Published source baseline: v1.8.12.14** · **SIMULATED only** · **Proprietary, all rights reserved**

This public edition is a selected, sanitized Agent Trader snapshot, not the private development repository. The published executable source is .14. Later functionality (four paper-trader variants in .15, optional backups in .16, and the single-install data-integrity update in .17) is documented for release-history context only; those executables and installation packages have not been published here. Do not assume later commands, features or fixes are included in this checkout.

### Install the public v1.8.12.14 edition

1. Obtain the approved v1.8.12.14 package or use this repository's source at the verified .14 commit. Review its README, dependencies and manifest where supplied.
2. Stop any existing installation, make a backup, and follow the package's `SETUP_AND_START.command` workflow. Its historical installer bootstraps the local environment and attempts to recover the richest journal; it is not the later checksum-protected .17 in-place updater. Review migration behavior and retain original files before proceeding.
3. Use your own authorized Schwab credentials; verify SIMULATED mode and the Schwab provider. If the normal realtime launcher reports mock data, failed recovery or incomplete credentials, stop and investigate. MockBroker is reserved for explicit developer/tests. 
4. Use `START_AGENT_TRADER.command` on subsequent sessions. Public .14 contains Main and Shadow research, not the later four-trader setup.

The latest private build is not offered as a public download. Request any additional version or permission from the repository owner; public visibility does not mean open-source licensing, permission to redistribute, or access to the private project.

## What Agent Trader does

Agent Trader is a Python-based event-driven QQQ long-call/long-put **paper-trading and research application**. It combines a persistent Schwab streaming market-data connection with REST/context refresh, multi-timeframe candles, market-structure analysis, named tactical setups, a risk governor, simulated position management and a local SQLite research journal. It never submits live broker orders in the documented builds.

- Desktop Streamlit dashboard: configuration, market context, diagnostics, risk, position management, research, Review Center and exports.
- Mobile Remote Console: a monitoring-only viewer for live state, activity, histories and connection health; it cannot place or close broker orders.
- Multi-timeframe context: session/higher-timeframe direction and 5m structure, with 2m primary fast execution and 1m confirmation/timing in the managed strategy.
- Named tactical setups include EMA pullback, VWAP reclaim/rejection, breakout retest, opening-range retest, squeeze release, higher-timeframe level rejection, and the separately confirmed bullish capitulation reversal. Failed Retest Continuation remains a research setup under the .5 managed policy.
- Context, market structure, relative volume, volatility, intermarket data and GEX are inputs to analysis; an isolated indicator does not guarantee entry.
- Risk protections include quote/spread checks, position and daily ceilings, cooldown, same-direction reset, emergency premium stop, fast profit protection, profit locks, defensive management and manual emergency stop. All settings are software controls, not actual account balances or financial results.
- Paper fills generally use ask-to-enter and bid-to-exit; the model is not a guarantee of real fills, liquidity, fees or execution.

## Architecture

```text
Schwab Streamer + authorized REST market data
                    |
           Persistent realtime engine
                    |
       Candle/context + decision and risk
                    |
       Paper execution + local SQLite journal
                    |
       Local realtime state / research records
             |                    |
     Remote Console          Streamlit desktop
     127.0.0.1:8765          127.0.0.1:8501
             |
     Optional private Tailscale access
```

Closing a browser does not stop the engine. Stop the Terminal running the realtime suite and verify that all processes are stopped before maintenance. Keep market-data collection separate from any future live-order functionality.

## Environment and setup

- macOS is the documented desktop workflow; Python 3.11–3.13, with Python 3.12 a practical supported choice. The release bootstrap creates a project-local virtual environment and installs the dependencies in [requirements.txt](requirements.txt). Third-party packages remain under their own licenses.
- Python/Streamlit plus pandas, Plotly, SQLite, Schwab-py and optional Tailscale underpin the application. Authorize your own Schwab developer app using the official Schwab portal and local credential workflow. Copy the example environment only as directed by the installer; never upload real credentials, account identifiers or OAuth tokens.
- Always stop every engine and collector outside market hours, ensure no positions remain open, and make a verified backup of local configuration and SQLite journals (including relevant WAL sidecars). Never overwrite the only copy of historical data.
- Daily startup: run `START_AGENT_TRADER.command`. Do not use the legacy `RUN_PAPER_TRADER.command` as the normal realtime entry point. Confirm provider is Schwab, mode is SIMULATED, live-order lock is active, and data health is current. If authentication or data health fails, investigate rather than bypassing protections.
- Optional phone monitoring: install and configure Tailscale on your Mac and phone; run `ENABLE_IPHONE_ACCESS.command`, open the private HTTPS console in Safari and optionally add it to the Home Screen. Use `CHECK_IPHONE_ACCESS.command` or `DISABLE_IPHONE_ACCESS.command` as needed. Do not enable public Funnel; limit tailnet access to trusted users.

## Schwab authorization and connection lifecycle

Use the dashboard's Controls & connections → REAUTHORIZE SCHWAB action, or the local `REAUTHORIZE_SCHWAB.command`, with the account owner controlling approval. Stop/coordinate the realtime engine and perform reauthorization outside market hours. The workflow verifies renewal using read-only QQQ data; never expose the authorization code or token. Use CHECK AUTH / `CHECK_SCHWAB_AUTH.command` afterward. An expired, invalid or rejected refresh token is a reason to reauthorize, not to force the engine to run. See [token lifecycle documentation](docs/SCHWAB_TOKEN_LIFECYCLE.md).

## Research data and configuration

Store private settings and journals locally. Review Center supports Eastern trading-date ranges and compact ZIP export, separating managed and Shadow research. Evidence can include entries, decisions, marks, events, post-exit quotes, configuration hashes, opportunity classifications and health diagnostics. A missing value is not zero, and a simulated result is not a broker transaction. Export data only into explicitly authorized private locations. Do not publish journals, exports, personal configurations or account information to GitHub.

| Area | Location / document |
| --- | --- |
| Review and configuration | Desktop `app.py`, `config/` and local Review Center |
| Engine and strategies | `src/` and `scripts/` |
| Tests / release tooling | `tests/`, `scripts/build_release.py` |
| Technical chronology | [CHANGELOG.md](CHANGELOG.md) |
| Realtime architecture | [REALTIME_ARCHITECTURE.md](docs/REALTIME_ARCHITECTURE.md) |
| Safety and disclosure | [SECURITY.md](SECURITY.md) |
| Software rights | [LICENSE.md](LICENSE.md) |

## Testing and engineering policy

Use local/synthetic fixtures, then version-specific automated and adversarial tests; do not use personal trade journals or broker credentials as repository fixtures. From the repository root with the relevant environment installed, `python -m pytest` runs the suite. See the specific release's changelog and evidence for test results; a passing historical suite is not an independent security audit or validation against a live broker.

Separate data, infrastructure, security and reporting fixes from strategy changes. Current validation freezes trading rules unless the owner explicitly approves a new strategy experiment. Document version, tested scope, exact source reference, package checksums, compatibility, limitations, and entry/exit/risk impact for each change. Never infer profitability from code releases.

## License and disclaimer

This is proprietary software, not an open-source grant. See [LICENSE.md](LICENSE.md) for the existing rights and authorization policy. See [SECURITY.md](SECURITY.md) for safe handling and reporting. This application is for paper-trading research and education, not a brokerage service, investment recommendation, or assurance of performance. Real-market execution would require separately reviewed code and safeguards.

## Development history

The earliest available technical release record is v1.7.0. See [CHANGELOG.md](CHANGELOG.md) for the detailed chronology, configuration semantics, affected components and regression evidence. Historical release numbers are not proof that an installer or source snapshot exists for every number; undocumented or mismatched versions must not be reconstructed or silently relabeled.

| Version(s) | Technical milestone |
| --- | --- |
| v1.7.0–v1.7.2 | Mobile Remote Console and private tailnet HTTPS access; unified desktop layout, health and rejection diagnostics. |
| v1.7.3 | Managed paper execution and separate unlimited Shadow research, simulated bid/ask fills, episode deduplication, managed risk and cooldown. |
| v1.7.4 | Read-only OAuth lifecycle inspection, reauthorization, token recovery and engine coordination. |
| v1.7.5 | Complete date-range Review Center packages, lifecycle evidence, configuration hashes and schema manifest. |
| v1.7.6/v1.7.7 | Human-readable display formatting (historical label inconsistent); stable temporary locations and SQLite parent recovery. |
| v1.7.8 | SQLite connection lifecycle and file-descriptor reliability. |
| v1.8.0 | Named tactical entry triggers, adaptive anti-chase, data-defense hysteresis, fast profit protection and post-exit evidence. |
| v1.8.1 | Malformed and non-finite data defenses, quote/risk validation, adversarial tests and mobile web hardening. |
| v1.8.2 | Quality-first session-direction authority, tactical setup constraints, quote freshness and daily loss-streak policy. |
| v1.8.3 | Intraday trend-day authority rebalance with execution confirmation. |
| v1.8.4 | Explicit Schwab reauthorization controls and coordinated recovery. |
| v1.8.5 | 2m execution authority, adaptive anti-chase, Green Day Protection and managed-compatible Shadow analysis. |
| v1.8.6 | Schwab OAuth denial handling and honest connection state; exact version metadata is not independently confirmed by the historical candidate branch. |
| v1.8.7 | Cross-setup same-direction re-entry guard, exhaustion vetoes and fee-only breakeven classification. |
| v1.8.9–v1.8.10 | Custom Review Center date-range controls and persistence. |
| v1.8.11 | Adaptive thesis release, stale-pivot limits and RANGE discipline. |
| v1.8.12 | Profit-retention ladder and separately confirmed Extreme Bullish Reversal. |
| v1.8.12.1 | Installer credential/token recovery across prior installations; independent OAuth state. |
| v1.8.12.2 | Multi-session historical journal recovery and range export verification. |
| v1.8.12.3 | Verified historical branch: union/deduplication of journals and stricter managed-entry selectivity; no original installer recovered. |
| v1.8.12.5 | Managed-entry policy sync; Failed Retest Continuation retained in research, quarantined in managed entries; minimum reset evidence. |
| v1.8.12.6–v1.8.12.7 | Reporting performance, bounded queries, ZIP timing, optional indexes and lock-tolerant concurrent startup. |
| v1.8.12.8–v1.8.12.12 | zlib-compressed evidence, recovery repair, verified startup gate, compactor syntax repair and dependency ordering. |
| v1.8.12.13–v1.8.12.14 | Signal/risk instrumentation and provider fail-closed startup; no intended strategy-rule change. |
| v1.8.12.15 | Four paper-trader variants, separate independent journals, extended-hour cloud context and revised factory sizing/risk settings. |
| v1.8.12.16 | Opt-in permanent journals and encrypted automatic backup/restore. |
| Data Integrity Hotfix 1 | Restores available compressed historical configuration and selected entry context; protects stored evidence during offline compaction; adds four-trader read-only export. |
| v1.8.12.17 | Unified single-install package containing .16 backup utility and Data Integrity Hotfix 1; existing settings and trading rules unchanged. |

No separate verified release was recovered for v1.8.8 or v1.8.12.4 (the .4-named candidate contains .2 version metadata). The original .6–.14 operational cohort retains the .5 managed-policy baseline; reporting/provider/input changes can still affect observed results. The .15 introduction of independent variants and new factory sizing is a genuine functional change, not just reporting. Past performance is not proof of future performance or causal evidence that a release improved returns.
