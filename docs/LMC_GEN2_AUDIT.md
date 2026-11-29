# LMC Gen 2 — Clean-Room Audit and Experimental Charter

Status: research only. Baseline trading logic remains frozen at Agent Trader v1.8.12.5.

## Non-negotiable baseline

Gen 1 (v1.8.12.5) is the control. No Gen 2 hypothesis may silently alter the baseline. Gen 2 work must live beside Gen 1 until identical-data evaluation demonstrates an improvement.

Promotion requires out-of-sample evidence after realistic ask-entry / bid-exit fills, fees and slippage assumptions. Primary metrics: expectancy in R, profit factor, max drawdown, downside-tail loss, trade count, setup/regime stability, capture efficiency, false-entry rate, missed-move rate, and sensitivity to parameter perturbation.

## Audit findings

### A1 — Strategy logic has accumulated overlapping authorities

Current behavior distributes directional authority across Context v2, Market Structure Brain, regime classification, decision hard rules, setup-specific rules, anti-chase, re-entry guards and risk blockers. Each layer has a defensible purpose, but several consume the same primitives (VWAP, EMA9/20, RSI, structure, ADX/RVOL, ATR and higher-timeframe alignment). This creates correlated evidence that can be counted more than once and makes marginal contribution difficult to measure.

Gen 2 hypothesis: separate the system into four explicit layers: State Estimation -> Opportunity -> Permission -> Position Management. A feature belongs to one primary layer unless an ablation proves that reuse adds independent information.

### A2 — Regime and Market Brain partially duplicate trend classification

`market_brain.py` scores 15m/5m/2m/1m trend and structure with hysteresis. `regime.py` separately labels trend/opening drive/exhaustion/compression/squeeze using many of the same frames and features. Entry modules then consume both. This can create hidden double gating and inconsistent states (e.g. durable trend vs neutral/mixed regime).

Gen 2 hypothesis: one canonical market-state object should own direction, trend strength, volatility state, compression/expansion, location and uncertainty. Setup modules should consume that state rather than independently re-classifying it.

### A3 — Setup library risks taxonomy overfitting

EMA pullback, VWAP reclaim/rejection, breakout retest, failed retest continuation, opening-range retest, squeeze release and level rejection are useful human descriptions, but many are manifestations of a smaller set of primitives: directional impulse, retracement, level interaction, confirmation and expansion. The growing taxonomy increases thresholds and branch count.

Gen 2 hypothesis: test a smaller event grammar: IMPULSE -> RESET -> CONFIRMATION, plus REVERSAL as a separately validated family. Keep legacy setup labels as diagnostic tags, not necessarily as separate trading policies.

### A4 — Hard thresholds are numerous and locally optimized

Examples include trend establishment scores, score edges, reversal confirmations, pivot maximum age, ADX/RVOL thresholds, RSI exhaustion thresholds, EMA tolerances, ATR reset distances, session/execution gates and setup-specific thresholds. These are understandable responses to observed failures, but a dense threshold surface is vulnerable to historical-path dependence.

Gen 2 hypothesis: measure parameter stability, not just best values. Prefer broad plateaus of acceptable performance. Any candidate that wins only in a narrow threshold band fails promotion.

### A5 — Entry location deserves first-class modeling

The current system has substantial direction/context intelligence but entry location is enforced through multiple downstream mechanisms: tactical triggers, anti-chase, EMA/VWAP proximity, day extremes, exhaustion and reset logic. Correct direction with poor location is still a bad options trade.

Gen 2 hypothesis: create a standalone Location Quality score based on normalized distance from VWAP/EMA/structure/day extreme, recent impulse size in ATR, retracement depth, option spread/liquidity and available room to the next structural/gamma obstacle. Permission should require both directional edge and acceptable location.

### A6 — Re-entry is a policy deserving empirical survival analysis

v1.8.12.5 requires time plus reset evidence and quarantines FAILED_RETEST_CONTINUATION from managed entries. This is safer than immediate repeated entries, but 3 minutes / 0.35 ATR remains a policy hypothesis.

Gen 2 experiment: for every stopped/closed signal, measure forward opportunity at 1, 2, 3, 5, 8, 13 and 21 minutes and at 0.2/0.35/0.5/0.75/1.0 ATR resets. Segment by exit reason, side, regime and whether the original thesis survived. Choose re-entry from expectancy, not a single global constant if the data supports segmentation.

### A7 — Exit policy is global where conditional policy may be superior

The current no-fixed-target ladder protects roughly 0.5R increments after +1R and includes fast +0.5R protection. That is materially better than an arbitrary fixed target, but trend expansion, range trades, reversal trades and opening drives may have different favorable-excursion distributions.

Gen 2 experiment: reconstruct MFE/MAE paths and compare the existing ladder against regime/setup-conditioned trailing policies, structure-only exits, time-aware exits and hybrid policies. Do not optimize on terminal P&L alone; measure tail risk and giveback.

### A8 — Option selection must be evaluated jointly with signal quality

The simulator buys at ask and exits at bid, which is appropriately conservative. But nearest valid ITM/ATM then one strike deeper ITM may not be optimal for every volatility/spread environment.

Gen 2 experiment: compare candidate contracts by effective spread cost, delta proxy where available, premium at risk, DTE, liquidity/quote quality and realized sensitivity to QQQ. Keep the underlying signal identical when testing contract policy.

### A9 — Risk governors can hide or manufacture apparent strategy quality

Green Day Protection, consecutive-loss shutdown, peak-P&L giveback, cooldown, one-position-at-a-time and setup quarantine change the observed managed cohort. They are valuable safety systems, but strategy expectancy and portfolio/risk-overlay expectancy must be reported separately.

Gen 2 requirement: report RAW SIGNAL, EXECUTABLE SIGNAL, MANAGED and RISK-OVERLAY cohorts separately.

### A10 — Research architecture is the biggest leverage point

The repository has strong regression/adversarial testing, detailed journaling, shadow trading and Review Center exports. The missing next step is a reproducible experiment harness that can replay identical historical evidence through competing policies and produce cohort-level comparisons without changing production behavior.

Gen 2 priority: build the research harness before building a replacement strategy.

## Proposed Gen 2 architecture

1. **State Estimator** — canonical direction probabilities/score, trend strength, volatility/compression, location, liquidity/data quality and uncertainty.
2. **Opportunity Detector** — minimal event grammar: impulse, reset, confirmation, reversal. Produces opportunities without permission to trade.
3. **Permission Engine** — checks edge, location, session context, anti-chase, contract quality and safety. Every rejection gets a machine-readable reason.
4. **Contract Policy** — ranks eligible QQQ options independently of the directional signal.
5. **Position Manager** — stop, MFE-aware protection, structural invalidation, time/range/trend-specific management.
6. **Risk Overlay** — daily/weekly limits and Green Day controls, measured separately from strategy edge.
7. **Experiment Harness** — deterministic replay, walk-forward splits, ablations, perturbation/stability tests and Gen1-vs-Gen2 scorecard.

## Experimental sequence

### Phase 0 — Freeze and provenance
- Pin v1.8.12.5 commit/config as control.
- Hash input datasets/configs for each experiment.
- Never rewrite historical outcomes.

### Phase 1 — Gen 1 decomposition
- Attribute every Gen 1 entry/block/exit to feature families.
- Compute blocker frequency and incremental value.
- Identify contradictory or redundant gates.

### Phase 2 — Exit and re-entry counterfactuals
- MFE/MAE path reconstruction.
- Existing ladder vs alternative management policies.
- Re-entry survival/expectancy matrix.

### Phase 3 — Simplified opportunity model
- Build event grammar in shadow/replay only.
- Preserve all current Gen 1 features in logged diagnostics for comparison.

### Phase 4 — Ablation and stability
- Remove one feature family at a time.
- Perturb thresholds +/-10%, +/-20% and relevant ATR/RSI/ADX ranges.
- Reject brittle improvements.

### Phase 5 — Walk-forward validation
- Chronological train/calibration/validation partitions.
- Final holdout untouched until hypotheses are frozen.
- Segment by trend/range, volatility, opening/midday/late day, CALL/PUT and major setup family.

### Phase 6 — Parallel paper shadow
- Gen 1 remains the managed control.
- Gen 2 generates shadow decisions against the same live snapshots.
- No broker execution.

## Promotion gates

A Gen 2 candidate is not promoted because it has higher gross P&L. It must show:

- positive and improved out-of-sample expectancy;
- no unacceptable deterioration in max drawdown or downside tails;
- improvement that survives fees/spread assumptions;
- performance across multiple market regimes rather than one lucky cohort;
- parameter stability under perturbation;
- enough sample size to avoid conclusions from a handful of trades;
- no look-ahead leakage;
- deterministic reproducibility from stored inputs;
- SIMULATED-only safety until separately approved.

## Immediate implementation target

Build `research/gen2/` as an isolated, read-only experimental package. First deliverable is a deterministic Gen 1 audit/replay scorecard, not a new live strategy. The harness should consume exported Review Center evidence and/or stored research-journal snapshots, then produce:

- cohort summary;
- setup/regime matrix;
- blocker audit;
- MFE/MAE and capture-efficiency report;
- exit counterfactual table;
- re-entry matrix;
- parameter-stability report;
- Gen 1 vs candidate comparison.

## Current recommendation

Do **not** rewrite the trading brain yet. The strongest next move is to make the existing system experimentally legible. Once we can quantify the independent contribution of each gate and management rule, Gen 2 can become simpler because evidence—not accumulated intuition—will tell us what to delete, retain or condition.
