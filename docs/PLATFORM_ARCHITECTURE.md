# Agent Trader architecture

Agent Trader runs a single realtime engine and a single Schwab streaming connection. The local console and dashboard read the state and research records produced by that engine. Each installation has its own configuration, OAuth token and SQLite journal.

- See [Realtime architecture](REALTIME_ARCHITECTURE.md) for the market data and execution flow.
- See [Schwab token lifecycle](SCHWAB_TOKEN_LIFECYCLE.md) for authorization and token renewal.
- See [Live validation checklist](LIVE_VALIDATION_CHECKLIST.md) for validation with realtime market data and simulated execution.
