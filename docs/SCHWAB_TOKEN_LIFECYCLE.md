# Schwab Token Lifecycle — v1.8.12.2

Schwab OAuth uses two credentials inside the local `schwab_token.json` file:

- The short-lived access token is refreshed automatically by `schwab-py` during normal API use.
- The refresh-token authorization is approximately seven days old from the original browser authorization. Automatic access-token refresh does not reset that original age.

Agent Trader never prints or exposes the token values. It only reads schwab-py's immutable `creation_timestamp` metadata.

## Console states

- **AUTH HEALTHY** — More than 48 hours remain. No action required.
- **AUTH RENEW SOON** — 24–48 hours remain. Plan after-hours re-authorization.
- **REAUTHORIZE TODAY** — Less than 24 hours remain. Renew before the next unattended workday.
- **AUTH EXPIRED / INVALID / MISSING** — The persistent Schwab engine will not start with that token.

The seven-day boundary is an estimate because Schwab controls actual expiration.

## Check without starting the bot

Double-click `CHECK_SCHWAB_AUTH.command`.

## Renew safely

1. Wait until after market hours.
2. In the desktop dashboard, open **Controls & connections** and click **REAUTHORIZE SCHWAB**.
3. Complete the Schwab browser authorization and callback on the Mac running Agent Trader.
4. The workflow safely pauses the realtime engine, replaces the token, verifies the new token with a read-only QQQ quote, and restarts the realtime engine automatically.
5. Wait for **SUCCESS** / **DONE** in Terminal, return to the dashboard, and click **CHECK AUTH**. Confirm **AUTH HEALTHY**.

Manual fallback: double-click `REAUTHORIZE_SCHWAB.command`; it uses the same guarded workflow. If new authorization fails, the old token is restored automatically when available and the prior realtime engine is restarted.

## Security boundary

- Never send or upload `data/tokens/schwab_token.json`.
- Never use the same token file from two running Schwab clients or two computers.
- Agent Trader's persistent engine uses the non-interactive `client_from_token_file` path. It will never unexpectedly open an OAuth browser while unattended.
- Live broker order execution remains absent and locked.
