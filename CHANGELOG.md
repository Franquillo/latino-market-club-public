# Agent Trader — Technical release history

This document records code, functionality, architecture, configuration semantics, safety behavior, and verification. It intentionally excludes individual trades, observed P&L, account balances, journal exports, credentials, tokens, recovery keys, and user-specific private settings. Monetary risk limits, if mentioned, are software settings, not actual balances or results.

## Release availability and maintenance policy

- The repository source baseline at the time of this documentation update is v1.8.12.14. Entries for v1.8.12.15, v1.8.12.16, and Data Integrity Hotfix 1 describe inspected standalone packages; their presence in this changelog does not mean their executable code has been published or deployed in this repository.
- v1.8.12.5 established the managed strategy baseline. v1.8.12.6–v1.8.12.14 were reporting, persistence, startup, provider, and instrumentation fixes, not intended entry/exit strategy changes. The data-provider correction can nevertheless affect the input data observed by the engine. v1.8.12.15 adds independent strategy variants and changes factory risk/sizing defaults; v1.8.12.16 adds backup facilities. The Data Integrity Hotfix intentionally preserves the .15/.16 trading rules.
- For every future release: record version and release status, affected code/modules, behavioral and configuration changes, migration/storage compatibility, safety implications, test results and limitations, deployment instructions, and whether entries/exits/risk are affected. Keep public and private technical histories aligned; do not copy private-only modules, secrets, journals, personal configuration or financial results to the public repository.
- The current validation policy is to keep trading logic frozen and separate any data-integrity, infrastructure, or reporting fix from strategy modification. Any proposed trading-rule change must be explicitly identified and approved before implementation.
- Historical coverage begins with the earliest available documented release, v1.7.0. No separate verified release record was recovered for v1.8.8, v1.8.12.3, or v1.8.12.4. They are not assumed to have been shipped. The original formatting entry was labeled v1.7.7, although the following v1.7.7 setup entry calls the formatting baseline v1.7.6; this inconsistency is preserved explicitly rather than inventing a version or date.

## Data Integrity Hotfix 1 — standalone patch for v1.8.12.15/.16

**Scope: reporting and offline maintenance only. Not a new strategy release.** The app's version stays unchanged.

- `src/lmc_agent_trader/review/package.py`: read historical `config_zlib` and legacy `config_json` rather than selecting placeholder JSON; verify known 16-character hashes against canonical SHA-256; distinguish hash-verified, legacy-unverified, unavailable/corrupt/mismatched payloads. Restore selected entry-context JSON from compressed indicator, market, GEX, option and setup evidence where present, retaining usable legacy fallback and marking conflicting or unavailable fields.
- `src/lmc_agent_trader/review/v18126_export_policy.py`: include `configurations/evidence_status.json` in the active compact export; retain explicit selected-entry evidence status. The alternate export path also includes configuration evidence status.
- `scripts/compact_research_db.py`: preserve already compressed bytes and original snapshot/link evidence; stop inferring snapshot identity from timestamps alone; compress legacy raw values only where no packed value exists. Refuse overwriting an existing output, unknown source schema, and row-count mismatches. Stage a new database, validate SQLite integrity/counts, and publish only on success. Existing migration wrapper remains unchanged; installing the hotfix does not run a migration.
- New optional `scripts/export_all_traders_evidence.py` and `EXPORT_ALL_TRADERS.command`: export raw trade-schema CSVs from Main, Shadow, Tight Protections and Ripster journals using read-only SQLite access. Local IDs stay separate, missing sources are explicitly reported, and the manifest identifies date ranges and availability. This is a supplementary local export, not a replacement for the Review Center or a full independent opportunity-history reconstruction.
- Installer checks original and patched checksums for the exact .15/.16 builds, creates backups of changed files, refuses an unexpected checksum, and supports repeat installation. Install with all bots stopped; restart normally. No settings, broker credentials, journal rows, package version, strategy decisions, order logic, sizing, exits, protection ladder, or P&L calculation are edited. No new broker orders are introduced.
- Verification on release copies: 11 existing reporting/storage tests passed on each base, plus three new targeted regression tests on .15 (25 total test executions). Three existing implementation files changed; 184 other original .15 files were byte-identical in comparison. Regression coverage includes repeated compaction, evidence hash recovery, corrupt/missing data, and separate-journal export. Live Schwab and the user's Mac were not tested. Permanently erased evidence cannot be reconstructed. The application installation must be patched separately.

## v1.8.12.16 — Permanent journals and automatic backup utility (standalone package)

- Adds `scripts/journal_backup.py`, `ENABLE_AUTOMATIC_BACKUPS.command`, and `BACKUPS.md`.
- Opt-in installer places the three local journals in a persistent application-support directory and binds the project configuration to those journals. Main and Shadow share a journal; Tight Protections and Ripster maintain separate journals.
- Uses the SQLite backup API on separate connections, verifies integrity and records row counts in a backup manifest. The utility creates dated encrypted disk images; a separate recovery key is required to restore them. Default destination is a configurable synced folder; off-device protection depends on sync completing. No credentials or recovery keys are part of version control.
- macOS LaunchAgent runs the backup on weekdays at 17:15 local Mac time; setup invokes a pre-upgrade snapshot when backup configuration exists. Restore opens the image read-only and writes verified copies to a fresh destination, rather than replacing a running journal.
- Release, setup, migration, package metadata, dashboard version labels, and related version assertions are updated. A source comparison with .15 confirmed identical trading-engine and strategy implementation files. Backup scheduling and restore were not exercised on a live Mac in this review.
- No trading logic, strategy rules, risk limits or execution safety change from .15. SIMULATED mode remains enforced.

## v1.8.12.15 — Four-trader paper test (standalone package)

- Main and Shadow remain available; Tight Protections and Ripster add two independently tracked paper variants. Main, Tight and Ripster use the three-contract factory setting and a revised per-trade risk ceiling; Shadow retains its separate two-contract configuration. No actual account values or results are represented here.
- Main retains the managed strategy baseline, one-open-position rule, tactical entry confirmation, re-entry reset, premium protection and normal profit-lock ladder. Shared risk defaults retain the daily count ceiling, daily/weekly risk controls, and three-consecutive-loss default.
- Tight Protections (`simulation/tight_protections.py`) reuses the managed entry engine and risk controls but overrides the profit-lock ladder with quarter-R triggers from +1R through +3R and locks one-half R behind each trigger. Uses an independent SQLite journal with the `_tight_protections` filename suffix.
- Ripster (`simulation/ripster.py`) uses completed ten-minute bars with extended-hours 04:00–19:59 ET input, requiring all ten minute observations and non-stale bars. EMA 5/12 and 34/50 use the bar's high-low midpoint. Implements three named setups: GAP_AND_GO (opening gap above prior close and premarket-high breakout with slow-cloud alignment); CLOUD_PULLBACK (directional fast-cloud pullback and resumption with slow-cloud alignment); GAP_DOWN_CURL (gap-down reclaim of premarket low with rising fast EMA and aligned cloud, prior-close target). Duplicate setup/side/bar entries are suppressed in the separate journal. The Ripster entry start is 09:31 ET.
- Ripster exits use the underlying invalidation level, applicable level/gap target, or a completed ten-minute close through the fast cloud, subject to inherited base safety exits. Overrides disable managed anti-chase, trend-follow/entry-library, re-entry reset, ratcheting structure, stagnation, defense, profit-lock and fast-profit-protection policies in this independent variant; the main trader is not changed to use these Ripster rules.
- Realtime service coordinates the four paper engines using shared market context, extended-hours candles, and chain subscriptions for open positions. Remote monitor exposes four histories and live 5- and 15-minute charts. The Main/Shadow review export retains its original journal scope; independent histories require distinct export sources.
- This is a real functional expansion and change to factory sizing/risk policy, not a reporting-only release. It remains paper-only with no live broker order code.

## v1.8.12.14 — Schwab provider recovery guard

- Forces BROKER_PROVIDER=schwab during upgrade when valid Schwab credentials are present.
- Normal realtime startup now refuses to launch on MockBroker instead of silently consuming deterministic mock data.
- SIMULATED execution and live-order lock remain enforced.
- No trading logic changes.

## v1.8.12.13 — Research journal instrumentation repair

- Reconnects realtime AgentDecision journaling to the strategy_signals evidence channel.
- Persists RiskGovernor decisions for managed entry evaluations with their true timestamps.
- Corrects the stale realtime dashboard version label.
- Adds regression coverage for both previously empty evidence tables.
- No trading logic changes.

## v1.8.12.12 — Recovery dependency bootstrap fix

- Installs/activates the release virtualenv before historical recovery.
- Migration explicitly uses the release virtualenv Python, fixing missing pandas/dependency failures.
- Retains verified historical recovery and compactor compile guards.
- No trading logic changes.

## v1.8.12.11 — Compactor syntax repair

- Repairs literal escaped-newline corruption in the historical database compactor.
- Adds a compile regression test for the compactor.
- Preserves the hard verified-recovery startup gate from v1.8.12.10.
- No trading logic changes.

## v1.8.12.10 — Hard historical recovery gate

- Startup now aborts instead of silently launching with an empty/incomplete research journal when recovery fails.
- Historical migration verifies session/trade/opportunity/snapshot counts before the realtime suite starts.
- Added visible progress for large compact migrations.
- Corrected stale v1.8.12.2 realtime UI labels.
- No trading logic changes.

## v1.8.12.9 — Migration recovery repair

- Repairs already-created empty destination journals from the richest prior Agent Trader research database.
- Removes the file-exists shortcut that caused v1.8.12.8 to show zero historical Review Center counts.
- Keeps a pre-repair destination backup and retains the v1.8.12.8 compact lossless storage architecture.
- No trading logic changes.

## v1.8.12.8 — Lightweight research storage

- Removed byte-for-byte opportunity snapshot duplication.
- Compressed canonical market snapshots and large opportunity evidence payloads losslessly.
- Added compact migration from the richest prior research journal with integrity/count verification.
- Preserved v1.8.12.5 trading logic unchanged.

## v1.8.12.7 — Concurrent SQLite startup hotfix

- Adds a 30-second SQLite busy timeout and bounded retry/backoff for reporting-index creation while realtime, dashboard and remote console share the journal.
- Index initialization is an optional optimization: when the schema stays locked, startup continues and future idempotent initialization retries.
- Regression tests cover persistent locks and locks clearing on retry; corrected editable-install metadata and made realtime/remote console version reporting derive from the package version. CI derives release name from package metadata.
- No trading behavior changed from v1.8.12.5; retains .6 reporting optimizations.

## v1.8.12.6 — Review Center export reliability

- Range-bounds risk decisions and unlinked events; uses indexes on creation timestamps for strategy signals, risk decisions, agent decisions, market snapshots, paper events and shadow events. Removes redundant sorting ahead of the compact reducer.
- Decreases ZIP compression level from 9 to 6; adds real Streamlit export progress and `export_timings.json` load/derive/compress/total timing metadata.
- Adds bounded loading/index/timing regression coverage and a sanitized CI release artifact after supported Python tests.
- No change to entries, exits, scoring, anti-chase, risk, profit ladder, shadow or safety logic.

## v1.8.12.5 — Managed-entry policy synchronization

- Quarantines FAILED_RETEST_CONTINUATION in managed trading while preserving it in Shadow and research.
- Same-direction managed re-entry must show a real reset: at least three minutes and 0.35 ATR reset evidence. The final policy sync restricts the new reset behavior to explicit runtime configuration; code and factory defaults are synchronized.
- Retains 2m-primary/1m-confirmation, 5m structure, session/HTF authority, tactical setup requirement, adaptive anti-chase, one-position management, five-minute cooldown and Green Day Protection.
- Retains the two-contract factory sizing, 25% premium stop, fast +0.5R within 90 seconds to fee-adjusted breakeven, and +1R/+1.5R/+2R/+2.5R/+3R triggers locking +0.5R/+1R/+1.5R/+2R/+2.5R; fixed target off.
- This is a strategy-policy release; subsequent .6–.14 work retains this baseline. SIMULATED only.

# v1.8.12.2 — Multi-Day Research History Recovery Hotfix

- Fixed the root cause of the incomplete multi-day compact analysis export: the review-package code could export multiple days correctly, but the installer had migrated the SQLite research journal only from the immediately previous version folder. A downloaded/partially initialized intermediate build could therefore hide the richer cumulative journal still present in an older install.
- Database migration now inspects every prior Agent Trader installation and selects the **richest cumulative research journal**, prioritizing distinct recorded trading sessions, then latest trading date and substantive managed/shadow/opportunity history. A noisy one-day database with thousands of snapshots cannot beat a multi-session historical journal.
- The selected database is copied with SQLite's backup API so WAL state is preserved safely without copying partial sidecar files.
- Added a regression that recreates the actual failure mode: newest folder has no useful journal, a newer sparse database contains only fresh snapshots, and an older build contains the full multi-session history. Migration must recover the older complete journal.
- Added a true multi-day Review Package regression proving trades from every selected session survive into `01_managed_trades.csv` and `02_trade_evidence_summary.csv`.
- No strategy, scoring, risk, entries, exits, profit ladder, Extreme Bullish Reversal, Streamer, contract selection, paper execution, or SIMULATED-only safety behavior changed from v1.8.12.1.

# v1.8.12.1 — Installer Private-State Recovery Hotfix

- Fixed the installer bug exposed during the v1.8.12 upgrade where the migrator trusted only the immediately previous Agent Trader folder for `.env` and OAuth state; a partially migrated folder could therefore hide valid private state stored in an older install.
- Migration now searches all prior Agent Trader installations from newest to oldest for missing private environment values and for the newest valid Agent Trader `schwab_token.json`.
- Generalized previous-version discovery to support four-part and future numeric hotfix versions such as `v1.8.12.1`.
- No strategy, scoring, risk, exits, profit ladder, Extreme Bullish Reversal, Streamer, contract selection, paper execution, or SIMULATED-only safety behavior changed from v1.8.12.

# v1.8.12 — Profit Retention & Extreme Bullish Reversal

- Recalibrated the default profit-lock ladder to limit giveback after the configured profit-lock trigger. Fast +0.5R-in-90s protection still moves to fee-adjusted breakeven, but once peak progress reaches +1R the new ladder protects approximately 0.5R of maximum giveback: **+1R→+0.5R, +1.5R→+1R, +2R→+1.5R, +2.5R→+2R, +3R→+2.5R**.
- Added a dedicated **Extreme Bullish Reversal** setup for QQQ capitulation lows. The setup requires extreme 15m RSI + Bollinger excursion + relative-volume climax + 1h lower-Bollinger capitulation context before it can arm.
- An extreme reading alone never opens a CALL. Countertrend CALL authority is granted only after 1m EMA20/EMA9 recovery, 2m EMA9 recovery, RSI recovery, no fresh low, and a configurable ATR rebound from the capitulation low.
- While the bullish capitulation watch is active, fresh PUT chasing is blocked until the extreme resolves or bullish reversal confirmation occurs.
- The reversal authority is intentionally **one-sided**. Overbought 1h/Bollinger extremes do not authorize automatic PUT fades; no symmetric bearish reversal rule was added.
- Exposed reversal thresholds in Configuration Center and added higher-timeframe Bollinger/RVOL fields to Context v2 for transparent diagnostics.
- Migration from older builds intentionally applies the approved v1.8.12 profit ladder and reversal defaults rather than restoring the looser prior ladder.
- Preserved the 25% emergency premium stop, two-contract sizing, Green Day Protection, same-direction re-entry reset, Schwab Streamer/data-defense architecture, Review Center behavior, and SIMULATED-only execution.

# v1.8.11 — Adaptive Thesis Release & RANGE Discipline

- Split trend invalidation from full reversal confirmation: a broken durable BULL/BEAR thesis can now release to RANGE after consecutive 5m structure failure + opposing 2m/5m execution + challenged 15m evidence, even while slower session context is still lagging.
- Full opposite-trend confirmation remains stricter; releasing the old thesis no longer automatically declares the new one.
- Added a default 30-minute max age for 5m higher-low/lower-high entry authority. Older pivots remain context but no longer anchor new entry/invalidation logic or newly armed paper structure exits.
- Added a default 90/100 raw directional-entry floor inside neutral RANGE regimes.
- Capped reported RANGE directional confidence at 79/100 and removed STRONG CALL/PUT labeling inside RANGE while preserving raw alignment scores in research evidence.
- Reviewed data-degradation recovery behavior. Existing data-safety thresholds remain unchanged.
- Added regression coverage for sticky-bear release, stale 5m pivots, RANGE entry floor/confidence cap, and stale paper structure arming.
- Preserved profit-locks, 25% emergency premium stop, two-contract sizing, Green Day Protection, Schwab Streamer architecture, Review Center date behavior, and SIMULATED-only execution.

# v1.8.10 — Review Center Date Persistence Fix

- Removed the forced full-app rerun callback from Review period, Start date, and End date widgets.
- Fixed the regression where selecting a custom date could immediately revert to the fallback/latest recorded date because the rerun aborted before the date widgets were rebuilt.
- Kept custom calendars unrestricted: any start/end date can be selected, and the report simply includes data that exists inside that window.
- Added regression coverage preventing forced rerun callbacks from being reintroduced into Review Center controls.
- Corrected `scripts/migrate_from_previous.sh` release identity to v1.8.10.
- No trading strategy, risk, scoring, contract-selection, Schwab Streamer, or paper-execution behavior changed.

# v1.8.9 — Review Center Date Constraint Removal

- Fixed Custom range interactions inside the auto-refreshing Streamlit fragment so changing Review period or custom dates escalates to a full-app rerun instead of leaving stale duplicated UI sections.
- Replaced long custom-date selectboxes with two simple calendar inputs directly under Review period.
- Added an immediate selected-range line above the Review Center summary cards.
- No trading logic, scoring, risk, option selection, paper execution, Schwab streaming, or review-package evidence rules changed from v1.8.7.
- Live broker execution remains absent and locked; this build is SIMULATED only.

# v1.8.7 — Entry Location & Loss-Streak Classification

- Protected breakeven trades that finish slightly red only inside their actual round-trip fee envelope are now **NEUTRAL** for the consecutive-loss shutdown instead of counting as failed trades.
- Re-entry protection is now **same-direction across tactical setup names**. Switching from `FAILED_RETEST_CONTINUATION` to `BREAKOUT_RETEST` no longer bypasses the reset requirement.
- A same-direction re-entry becomes eligible only after the directional thesis clears or the tactical trigger genuinely disappears into an ARMED/no-trigger state and later re-triggers.
- Added a continuation-specific **5m/15m exhaustion veto** (default PUT thresholds: 5m RSI <=25 and 15m RSI <=20; symmetric CALL thresholds >=75 / >=80). `FAILED_RETEST_CONTINUATION` is only vetoed by this durable exhaustion rule when 2m is also extreme, preserving qualifying failed-retest entries.
- Continuation setups no longer receive a blanket exemption from the session-high/session-low anti-chase veto merely because their setup name contains a retest.
- Added regression tests for fee-only protected breakevens, real losses after breakeven protection, cross-setup re-entry blocking, tactical-reset release, and higher-timeframe continuation exhaustion.
- Preserved the 2m-primary/1m-confirmation hierarchy, two-contract sizing, 25% emergency premium stop, profit-lock ladder, Schwab Streamer architecture, and SIMULATED-only execution.

# v1.8.6 — Schwab OAuth Recovery & Honest Connection State

- Startup now performs a live read-only QQQ verification before launching the realtime engine.
- A server-side `invalid_grant` / invalid-expired-revoked refresh token immediately overrides the local age countdown and requires reauthorization.
- Successful reauthorization clears the rejection marker only after a live QQQ request succeeds.
- Long-lived cached Schwab brokers detect a newly issued OAuth token and rebuild their `schwab-py` client automatically.
- A successful manual REST snapshot immediately reruns the dashboard so a stale `SCHWAB ERROR` badge cannot remain after the connection is healthy.
- Trading logic, 2m/1m execution hierarchy, paper risk rules and live-order lock are unchanged from v1.8.5.

# v1.8.5 — 2m Execution Authority, Adaptive Anti-Chase & Green Day Protection

- Made **2m** the primary fast execution timeframe; 5m structure/regime stays authoritative and 1m becomes timing/confirmation rather than a standalone entry veto.
- Reworked anti-chase to require 2m exhaustion confirmed by 1m. Confirmed tactical resets inside strong directional regimes now receive a default **1.0 ATR** extension allowance and higher RSI thresholds (**2m 80 / 1m 75**) before a hard veto.
- Preserved the day-extreme veto for entries that have not demonstrated a genuine pullback/retest reset.
- Added **Green Day Protection**: after the configured day-P&L activation threshold or a 3R winner, three losing trades since the realized P&L high-water mark stop new entries; small winners do not reset that count unless a new daily P&L peak is made.
- Added a default **30% realized peak-P&L giveback** circuit breaker.
- Added Configuration Center controls for all new anti-chase and Green Day thresholds.
- Kept raw shadow unlimited and added `08b_managed_compatible_shadow.csv`, a one-position/cooldown/daily-risk/Green-Day counterfactual with anti-chase intentionally omitted.
- Review summaries now distinguish raw shadow P&L from managed-compatible shadow P&L.
- Added regression tests for trend/retest anti-chase allowance, true >1 ATR exhaustion, 1m-only noise, Green Day failure counting, peak giveback and managed-compatible shadow overlap handling.
- Preserved v1.8.4 Schwab reauthorization workflow and SIMULATED-only safety. Live broker order execution remains absent and locked.

# v1.8.4 — Schwab Reauthorization Control

- Added a real **REAUTHORIZE SCHWAB** action to **Controls & connections** instead of showing a warning with no UI path.
- The desktop action opens the local macOS Terminal authorization workflow; Schwab login/approval still requires the account owner.
- Reauthorization now pauses the realtime engine safely, renews the OAuth token, verifies it with a read-only QQQ quote, and restarts the realtime engine automatically.
- Added a realtime-engine PID file so authentication maintenance can coordinate with the single-streamer lock without concurrent token writes.
- Added **CHECK AUTH** to re-read token lifecycle state after the browser flow completes.
- Failed OAuth attempts restore the previous token and restart the prior realtime engine when it had been running.
- No strategy, scoring, risk, option-selection, trade-management, or execution-policy changes from v1.8.3.

# v1.8.3 — Intraday Trend-Day Authority Rebalance

- Kept 1h/30m/15m session context as a hard direction gate, so 1m/2m noise still cannot authorize a countertrend trade by itself.
- Changed opposing monthly/weekly/daily/4h context from an absolute veto to a score/caution penalty once both session context and 5m/2m/1m execution context are clearly aligned with the trade.
- Default intraday override now requires aligned session score **+25** and aligned execution score **+25**; the normal higher-timeframe countertrend floor remains **-45**.
- Added execution confirmation to the override, preventing a strong session score alone from bypassing higher-timeframe opposition.
- Added regression coverage for a bearish trend-day profile, hostile-HTF/mixed-execution false reversals, and strong-execution/weak-session false reversals.
- Full automated suite passes with **189 tests**.
- Preserved tactical-trigger requirements, anti-chase, contract safety, 5-minute cooldown, same-setup reset, daily loss controls, position sizing, stops, profit locks, Streamer behavior and SIMULATED-only execution.
- Live Schwab order execution remains absent and locked.

# v1.8.2 — Quality-First Entries & Stream Freshness

- Made 1h/30m/15m session context a hard entry-direction gate; 1m/2m now time entries instead of overruling durable trend context.
- Strengthened durable trend reversal confirmation with matching 5m, 15m and available session-context evidence.
- Restricted `LEVEL_REJECTION` to meaningful higher-timeframe levels by default and added trend/session, move-away and fresh local-structure confirmation.
- Strengthened `FAILED_RETEST_CONTINUATION` with durable-trend, session, 5m/15m and fresh continuation requirements.
- Added a hard day-high/day-low anti-chase veto for setups that have not proven a pullback/retest reset, independent of RSI exhaustion.
- Changed Streamer freshness to transport receipt age while preserving exchange timestamp age separately for diagnostics, preventing false stale-data defense events from Schwab Change-delivery omissions.
- Set the daily consecutive-loss default to 3 while retaining the user-facing enable/disable toggle and daily reset.
- Clarified that 25 managed trades/day is a safety ceiling for paper research, never a target; zero trades is valid when no A+ setup appears.
- Kept the 25% emergency premium stop, early +0.5R protection, +1R/+1.5R/+2R/+3R ladder, two-contract size and fixed-profit-target-off behavior unchanged.
- Live Schwab order execution remains absent and locked.

# v1.8.1 — Adversarial, Stress & Security Hardening

- Added permanent adversarial-resilience tests for malformed and non-finite Schwab/Streamer market data.
- Fixed a fail-open condition where `NaN` or infinity could pass option-quote and risk validation.
- Fixed malformed option-chain containers and infinite DTE values that could crash contract selection.
- Hardened Schwab REST, Streamer, candle, overlay, GEX, setup, defense and review numeric ingestion to discard non-finite values.
- Added risk-governor validation for non-finite prices, nonpositive quotes, crossed bid/ask quotes and stops at or above entry.
- Verified transient data flapping preserves the existing stop and stale context cannot force an exit while the held-option bid remains executable.
- Added 56 permanent adversarial regression cases, increasing the automated suite from 125 to 181 tests.
- Completed separate low-file-descriptor, SQLite concurrency, 20,000-payload fuzzing, 25,000-row report, engine-cycle, migration-lock and remote-console security tests.
- No strategy scoring, position sizing, normal stop ladder, Schwab authentication or mobile-access workflow changed.
- Live Schwab order execution remains absent and locked.

# v1.8.0 — Tactical Entries, Data Hysteresis & Complete Exit Evidence

- Changed Market Structure Brain and Chart Trend Follow to context-only entry evidence; a named tactical pattern must trigger managed and shadow entries.
- Added configurable anti-chase protection using 1m/2m RSI, EMA9 extension, ATR, and nearby GEX walls/magnets.
- Rebuilt data degradation as a hysteresis state machine: DATA WATCH grace period, consecutive bad observations, one-time defensive stop tightening, consecutive healthy recovery observations, and a controlled safety exit only after the held-option bid itself remains unavailable.
- Added configurable fast-move gain protection for early +R spikes while retaining the existing profit-lock ladder.
- Changed consecutive-loss shutdown to count only the current Eastern trading day and added a user-facing on/off toggle.
- Added post-exit held-option quote capture at 5, 10, and 15 minutes with hypothetical P&L/R in the Review Center package.
- Preserved compact upload-ready date-range reports, human-readable formatting, Schwab token lifecycle protection, realtime streaming, Tailscale access, and SIMULATED-only execution.
- Live Schwab order execution remains absent and locked.

# v1.7.8 — SQLite Connection-Lifecycle Reliability

- Fixed the actual cause of the macOS setup failure: SQLite context managers were committing transactions but leaving file descriptors open until garbage collection.
- Added a closing SQLite connection class so every existing `with database._connect()` block now commits or rolls back and then immediately closes its connection.
- Added regression coverage proving connections are closed after each context and retained missing-parent-directory recovery.
- Validated the full suite under a 256-file-descriptor limit matching the constrained macOS environment that exposed the defect.
- Preserved all v1.7.7 formatting, Review Center, Schwab token-lifecycle, managed/shadow trading and realtime-streaming behavior.
- No trading logic, risk controls, simulated fills or data migration behavior changed.
- Live Schwab order execution remains absent and locked.

# v1.7.7 — Setup and Temporary-Database Reliability

- Changed setup tests to use a stable project-local temporary directory instead of macOS `/private/var/folders`.
- Re-create the SQLite parent directory before every connection to prevent transient `unable to open database file` failures.
- Added a regression test for temporary database parent recreation.
- Preserved all v1.7.6 human-readable date, money, percentage, R-multiple and duration formatting.
- No trading logic, risk controls, Schwab streaming, token lifecycle, review-package data or simulated-fill behavior changed.
- Live Schwab order execution remains absent and locked.

# v1.7.6 / v1.7.7 — Human-Readable Formatting Standard (historical version label inconsistent)

- Added a centralized formatting module for dates, date-times, money, percentages, scores, R multiples, quantities and durations.
- Standardized user-facing dates as month-day-year and date-times with Eastern-time labels.
- Standardized currency precision and explicit positive/negative signs where useful.
- Applied consistent formatting to dashboard tables, Research Lab, mobile Remote Console, charts and generated HTML review reports.
- Replaced numeric custom-range date inputs with human-readable date selectors.
- Kept raw CSV/JSON evidence, database values and review ZIP filenames machine-friendly and fully precise.
- No trading, risk, Schwab streaming, token lifecycle, paper-fill or shadow-execution logic changed.
- Live Schwab order execution remains absent and locked.

# v1.7.5 — Complete Date-Range Review Packages

- Added a centralized Review Center under Paper Trader.
- Added quick daily, weekly, monthly, last-30-days, all-data and custom Eastern-time date ranges.
- Added one Complete Review Package ZIP as the primary export workflow.
- Added summary.html, one-row-per-trade evidence, entry snapshots, decision windows, management timelines, trade events and post-exit analysis.
- Added managed, shadow, rejected/armed, re-entry, system-health, agent-decision, snapshot, signal and risk datasets.
- Added one self-contained HTML lifecycle report for every managed trade in the selected range.
- Added exact configuration-hash exports and copies of the current configuration files.
- Moved the old raw final-trades CSV and selected-trade HTML/marks downloads under Advanced exports.
- Added package-schema manifests and a README explaining how to join evidence using trade_id.
- No trading, risk, Schwab streaming, token lifecycle or paper-fill logic changed.
- Live Schwab order execution remains absent and locked.

# v1.7.4 — Schwab Token Lifecycle Protection

- Added read-only lifecycle inspection using schwab-py's immutable token `creation_timestamp`; token secrets are never displayed or logged.
- Added HEALTHY, RENEW SOON, REAUTHORIZE TODAY, EXPIRED, INVALID and MISSING authorization states.
- Added Schwab authorization status to the desktop controls, mobile header, Remote Console Health page and phone setup page.
- Added optional mobile notification when Schwab re-authorization becomes urgent.
- Added `CHECK_SCHWAB_AUTH.command` for a safe local status check.
- Added `REAUTHORIZE_SCHWAB.command` with engine-lock protection, temporary token backup, QQQ quote validation and automatic rollback on failure.
- Changed the persistent broker client to non-interactive token loading so an unattended engine never opens an OAuth browser unexpectedly.
- Normal access-token refresh remains automatic through schwab-py.
- Managed-paper and unlimited-shadow trading logic is unchanged.
- Live Schwab order execution remains absent and locked.

# v1.7.3 — Managed Execution + Unlimited Shadow Research

- Added a separate research-only shadow execution engine with no daily trade-count cap.
- Records one shadow trade per unique CALL/PUT setup episode, then requires the setup to reset before counting a new episode.
- Shadow trades use live Schwab option quotes with ask-to-enter and bid-to-exit simulation, but never call the broker and never consume the managed-paper allowance.
- Increased the managed paper ceiling to 25 entries per trading day while retaining one open managed position at a time.
- Kept a 5-minute managed cooldown and added a genuine same-side/same-setup reset requirement before managed re-entry.
- Removed the old positive-P&L/strong-setup extended-trading gate; the count ceiling is now straightforward, while existing loss, quote, spread, session and risk controls still apply.
- Added separate database tables and events for shadow trades, including setup, regime, entry/exit, MFE, MAE, P&L and exit reason.
- Added managed-vs-shadow performance, setup/regime breakdowns, rejected/armed opportunity counts and re-entry-attempt reporting to Research Lab.
- Added shadow status and recent shadow trades to the Remote Console API.
- Migration now preserves private settings and history while enforcing the approved 25-managed/unlimited-shadow testing policy.
- Live Schwab order execution remains absent and locked.

# v1.7.2 — Dashboard Hierarchy & Diagnostics

- Simplified the main header to four operational signals: realtime engine, paper automation, Schwab data and emergency-stop state.
- Moved REST refresh, legacy polling, paper automation, emergency stop, remote links and detailed connection information into a collapsed Controls & connections panel.
- Kept one consolidated Active Position & Risk section and removed remaining visual repetition.
- Replaced the decorative QQQ sparkline with a Current Trend summary, structure strength and EMA context.
- Added explicit CALL/PUT rejection diagnostics for spread, delta, premium, volume, quote freshness and other configured requirements.
- Split Paper Trader into Performance, Statistics, Trade review and Journal views.
- Grouped repeated cooldown and entry-block events in the main journal and Remote Console activity feed.
- Expanded Remote Console Health with WebSocket freshness, chart freshness, REST-cycle duration, decision latency, CPU, memory and uptime.
- Standardized semantic colors: green success, blue information, yellow waiting, orange warning, red danger and purple strategy/brain context.
- Increased section-heading hierarchy and spacing across desktop and mobile layouts while preserving the mobile-first console.
- No entry logic, exit logic, risk rules, Schwab streaming behavior or paper-execution behavior changed.

# v1.7.1 — Unified Main Dashboard Design

- Applied the Remote Console visual system to the full Streamlit dashboard.
- Unified background, typography, card radius, borders, shadows, pills, tabs, buttons, alerts, tables and responsive spacing.
- Preserved all full-dashboard research, configuration, validation, GEX, history and system functions.
- Kept the mobile Remote Console unchanged while making both interfaces feel like one Latino Market Club product.
- No trading logic, risk rules, Schwab streaming behavior or paper-execution behavior changed.

# v1.7.0 — Unified Mobile Remote Console

- Replaced the separate development-style cockpit with a mobile-first Remote Console.
- Added bottom navigation for Live, Trades, Activity, Health and More.
- Consolidated active position, P&L, stop, R multiple, defense and time into one card.
- Added recent trade journal and engine event log to the remote interface.
- Added quote, context, decision-latency, uptime, memory and Data Gate health views.
- Added PWA manifest, Home Screen support and browser notification prompts.
- Changed Tailscale Serve setup to the current CLI syntax.
- Made the standard HTTPS Tailscale URL point to the unified Remote Console.
- Kept the full Streamlit dashboard available on Tailscale HTTPS port 8501.
- Preserved SIMULATED-only execution and the live-order lock.
