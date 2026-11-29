# Live Validation Checklist

Date: __________  Market session: __________  App version: v1.8.12.2

## Connection

- [ ] Engine status is LIVE.
- [ ] Provider is Schwab.
- [ ] No duplicate-connection error.
- [ ] QQQ delayed flag is false.
- [ ] Security status is Normal.

## Thinkorswim comparison

- [ ] QQQ bid matches within normal market movement.
- [ ] QQQ ask matches within normal market movement.
- [ ] QQQ last matches within normal market movement.
- [ ] Selected call bid/ask match.
- [ ] Selected put bid/ask match.
- [ ] One-minute OHLC agrees after candle close.

## Latency and freshness

- [ ] QQQ quote age stays below 2,500 ms during active trading.
- [ ] Option quote age stays below 3,500 ms during active trading.
- [ ] Decision latency is visible and stable.
- [ ] Disconnecting the feed blocks entries.

## Brain behavior

- [ ] Bull trend remains bull during an orderly pullback.
- [ ] Bear trend remains bear during an orderly bounce.
- [ ] Direction flips only after actual structure invalidation.
- [ ] Continuation entry occurs only after resumption evidence.
- [ ] Exact blockers are understandable when no entry occurs.

## Paper execution

- [ ] Entry uses option ask.
- [ ] Open position uses current option bid for executable P&L.
- [ ] Exit uses option bid.
- [ ] Stop/profit-lock state updates while the dashboard is untouched.
- [ ] A temporary held-option/data interruption shows DATA DEFENSE, tightens the stop, and does not turn on the kill switch.
- [ ] Data recovery returns the position to normal management automatically.
- [ ] The manual kill switch exits at a valid bid or shows KILL EXIT PENDING without fabricating a fill.
- [ ] One event does not create duplicate trades.

Notes:

__________________________________________________________________

__________________________________________________________________
