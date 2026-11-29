# Latino Market Club — Agent Trader v1.8.12.14

Event-driven QQQ options paper-trading engine using Schwab streaming market data. Live broker order execution remains locked and no order-placement code is included.

## What changed in v1.8.12.14

- Fixes an upgrade bug where a packaged/default `BROKER_PROVIDER=mock` could survive migration even after valid Schwab credentials were recovered.
- Normal realtime startup now fails closed unless the configured market-data provider is Schwab. MockBroker remains available only through an explicit developer/test `--mock` launch.
- Keeps execution SIMULATED and live orders locked.
- Retains the v1.8.12.13 research-journal instrumentation repairs.
- No trading strategy, setup, score, stop, profit ladder, entry or exit logic changed.

## v1.8.12.13 research journal instrumentation

- Fixes empty Review Center `strategy_signals` evidence by journaling each durable realtime AgentDecision into the signal channel.
- Fixes empty `risk_decisions` evidence by persisting every managed-entry RiskGovernor approval/rejection with the actual evaluation timestamp.
- Fixes the stale realtime dashboard version label.
- Adds regression tests for both instrumentation paths.
- No trading logic, scoring, entry, exit, stop, profit ladder or risk thresholds changed.

## v1.8.12.12 recovery dependency bootstrap fix

- Fixes recovery startup ordering: the release virtualenv and dependencies are installed before historical migration runs.
- Historical migration explicitly prefers `.venv/bin/python`, preventing missing-package failures such as `ModuleNotFoundError: pandas`.
- Keeps the hard verified-recovery gate and compactor compile guard.
- No trading logic changes.

## v1.8.12.11 compactor syntax repair

- Fixes a packaging/source-generation defect in `compact_research_db.py` where literal `\\n` characters made the migration script invalid Python on macOS.
- Adds a CI compile check for the compactor so this exact failure cannot ship again.
- Retains the v1.8.12.10 hard recovery gate and verified historical-count checks.
- No trading logic changes.

## v1.8.12.10 hard historical recovery gate

- Historical recovery is now a hard startup gate: the app will not launch on an empty/incomplete journal while a richer prior journal exists.
- Migration failures are no longer swallowed by `SETUP_AND_START.command`.
- Recovery verifies sessions, managed trades, shadow trades, opportunities and snapshots against the selected source before startup.
- Large compactions print row-count progress so a 99 GiB recovery no longer looks frozen.
- Fixed the stale `v1.8.12.2 REALTIME STREAMER` UI label.
- Keeps the v1.8.12.8 compact/lossless storage architecture and v1.8.12.5 trading logic unchanged.

## v1.8.12.9 migration recovery repair

- Fixes the migration guard that allowed an already-initialized but empty destination database to bypass historical recovery.
- Every startup now compares the current journal with all prior Agent Trader journals and repairs it from the richest cumulative source when the current journal is less complete.
- A pre-repair backup of the destination journal is kept before replacement.
- Reuses the v1.8.12.8 lossless compact-storage migration; no trading logic changes.

## v1.8.12.8 lightweight storage release

### Lightweight lossless research storage

- Eliminates the byte-for-byte duplicate full market snapshot previously stored in every `opportunity_records` row.
- Stores the canonical full market snapshot once using zlib compression while preserving transparent access for research tools.
- Stores large GEX, configuration, market-context, indicator, setup-assessment and option evidence losslessly in compressed columns instead of repeated plain JSON.
- New opportunities reference their canonical market snapshot by ID/timestamp rather than copying ~150 KB every engine cycle.
- Upgrade migration builds a compact v1.8.12.8 database from the richest prior journal instead of blindly copying a huge legacy SQLite file.
- The migration preserves managed trades, shadow trades, opportunities, market snapshots, IDs, outcomes, events, configuration evidence and full snapshot/GEX payloads.
- Historical source folders are never modified; the old journal remains the rollback copy until the user validates the new build.
- **No trading strategy, scoring, entry, exit, stop, profit ladder, session/HTF authority, anti-chase, contract-selection or SIMULATED-only behavior changed.**

## v1.8.12.7 SQLite startup hotfix

### Concurrent SQLite startup hotfix

- Fixed the `sqlite3.OperationalError: database is locked` crash exposed by v1.8.12.6 when the realtime engine, Remote Console and Streamlit dashboard initialize the same migrated SQLite journal at nearly the same time.
- Review-index creation now waits for short-lived SQLite writers with a 30-second `busy_timeout` and bounded retry/backoff.
- Reporting indexes remain a performance optimization only: if another process retains the schema lock through every retry, startup continues instead of crashing the app; a later process/startup retries the idempotent index creation.
- Added regression coverage for persistent schema locking and for a lock that clears on retry.
- Corrected stale package metadata so editable installs identify the app as `lmc-agent-trader 1.8.12.7` rather than `1.8.12.2`.
- Realtime state and Remote Console now use the package version instead of stale hard-coded `1.8.12.2` strings.
- **No trading strategy, scoring, entry, exit, stop, profit ladder, session/HTF authority, anti-chase, contract-selection or SIMULATED-only behavior changed.**

## v1.8.12.6 Review Center improvements retained

- Review Center package generation keeps large reporting reads bounded to the selected date range instead of scanning the lifetime `risk_decisions` table and all unlinked paper events.
- Persistent reporting indexes accelerate strategy signals, risk decisions, agent decisions, market snapshots, paper events and shadow events.
- Duplicate opportunity sorting was removed.
- Compact ZIP compression uses level 6 instead of level 9 to reduce CPU time.
- Package generation reports real progress stages instead of only an indefinite spinner.
- Every generated package includes `export_timings.json` with phase timings and row counts for diagnosis.

## v1.8.12.5 trading logic retained

- `FAILED_RETEST_CONTINUATION` remains quarantined from managed entries while remaining available for shadow/research analysis.
- Same-direction managed re-entry requires the v1.8.12.5 reset policy.
- Session/higher-timeframe authority, tactical-trigger confirmation, anti-chase protection, Green Day Protection, one-position-at-a-time management and managed cooldown remain active.
- The **25% emergency premium stop** remains unchanged.
- Fast moves reaching **+0.5R within 90 seconds** still protect fee-adjusted breakeven.
- The profit-lock ladder remains **+1R→+0.5R, +1.5R→+1R, +2R→+1.5R, +2.5R→+2R, +3R→+2.5R** with no fixed profit target.
- Live broker order execution remains absent and locked.

## Current research status

v1.8.12.8 is the active operational build, with **v1.8.12.5 trading logic unchanged**. Strategy-validation results therefore remain comparable across the v1.8.12.6/.7 operational hotfixes.

## Install or upgrade on Mac

1. Stop the previous Agent Trader Terminal with **Control+C**.
2. Unzip `latino-market-club-agent-trader-v1.8.12.8.zip` beside the previous version folder.
3. Double-click `SETUP_AND_START.command`.
4. If macOS blocks it, right-click the file and choose **Open**.
5. Setup migrates `.env`, the Schwab token, database, open paper position, journal, profiles and configuration from the previous installation.
6. Confirm the local Remote Console opens at `http://127.0.0.1:8765` and the desktop dashboard opens at `http://127.0.0.1:8501`.
7. Open **Paper trader → Review Center** and generate the desired compact analysis package.

The previous folder is not modified.

## Configure iPhone access

Tailscale must already be installed and signed into the same account on the Mac and iPhone.

1. Start Agent Trader.
2. Double-click `ENABLE_IPHONE_ACCESS.command`.
3. Copy the **Main mobile console** URL printed in Terminal.
4. On the iPhone, connect Tailscale and open that URL in Safari.
5. In Safari, tap **Share → Add to Home Screen** for the app-style layout.
6. In the Remote Console, open **More → Enable alerts** to allow trade and health notifications while the web app is active.

Run `CHECK_IPHONE_ACCESS.command` to see current URLs and service status. Run `DISABLE_IPHONE_ACCESS.command` to remove only the Agent Trader Tailscale Serve configuration.

## Schwab authorization maintenance

When the app shows **AUTH RENEW SOON** or **REAUTHORIZE NOW**:

1. Wait until after market hours.
2. Open **Controls & connections** and click **REAUTHORIZE SCHWAB**.
3. Complete the Schwab browser authorization flow.
4. The workflow pauses the realtime engine, validates the renewed token with a read-only QQQ quote and restarts automatically.
5. Return to the dashboard and click **CHECK AUTH**; status should become **AUTH HEALTHY**.

`REAUTHORIZE_SCHWAB.command` remains available as the manual fallback.

## Daily startup

After installation, use:

`START_AGENT_TRADER.command`

Do not use `RUN_PAPER_TRADER.command`; that is the protected legacy polling engine.

## Safety

- `TRADING_MODE=SIMULATED`
- Live execution locked
- One persistent Schwab Streamer connection
- Manual kill switch reserved for emergencies
- Temporary data degradation uses defensive management instead of automatically latching the kill switch
- Remote Console is monitoring-only; it cannot place or close broker orders
