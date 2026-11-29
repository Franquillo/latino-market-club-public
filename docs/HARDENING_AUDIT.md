# v1.8.1 Hardening Audit

## Purpose

This audit attacked the existing simulated QQQ options application rather than trying to prove strategy profitability. The focus was fail-closed behavior, malformed market data, risk invariants, operational endurance, report size, local-server exposure and release hygiene.

## Findings fixed

The first adversarial run against v1.8.0 exposed two real robustness defects:

1. The risk governor could approve `NaN` or infinite entry, stop, target, bid or ask values because normal numeric comparisons with `NaN` evaluate false.
2. Option selection could accept non-finite quote fields or crash when DTE was infinity or the option-chain container had the wrong shape.

v1.8.1 rejects those values at ingestion and again at the risk boundary. Malformed option-chain containers now return no candidate instead of interrupting the engine.

## Permanent automated suite

- 181 tests passed.
- The suite includes 56 new adversarial regression cases.
- The full suite also passed with a 128-file-descriptor process limit.

## Extended stress and security checks

- 3,000 repeated SQLite state-write/read cycles with only 4 process file descriptors left open.
- 3,000 flat engine decision cycles without failure or descriptor growth.
- 2,000 open-position management cycles without failure or descriptor growth.
- Concurrent SQLite workload: 200 writes plus 2,000 dashboard-style reads.
- 20,000 randomized malformed option payloads without crashes or non-finite candidates.
- 25,000 repetitive full market-snapshot rows compressed into a 13,742-byte analysis ZIP.
- Remote-console root returned 200; path traversal returned 404; CSP, frame denial and MIME-sniffing headers were present.
- Source scan covered 60 Python files: no live order-placement/cancel/replace methods, no `eval`, `exec`, unsafe pickle/YAML, shell execution or packaged private runtime files found.
- Migration test confirmed `TRADING_MODE=SIMULATED`, `ENABLE_LIVE_TRADING=false`, blank live-unlock phrase, `.env` mode 0600, and preservation of the user's daily consecutive-loss toggle.
- ZIP path traversal, manifest integrity and private-file exclusion are checked on the final release package.

## Limits

This is a strong application-level QA, adversarial and operational hardening pass. It is not an independent penetration test of Schwab, Tailscale, macOS, Python dependencies or the user's local network. It also does not prove the trading strategy is profitable; that still requires clean forward paper-trading data across multiple market regimes.
