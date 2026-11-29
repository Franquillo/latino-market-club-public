# v1.8.12.2 Real-Time Architecture

```text
Schwab Streamer
      │
      ▼
Persistent real-time engine
      ├── candle builder and context refresh
      ├── market-structure and entry brain
      ├── defensive position manager
      ├── paper execution and SQLite journal
      └── atomic realtime_state.json
                │
        ┌───────┴────────┐
        ▼                ▼
Remote Console       Streamlit desktop
127.0.0.1:8765       127.0.0.1:8501
mobile monitoring    research/configuration
        │                │
        └──── Tailscale Serve ────┘
```

The browser is a viewer. Closing the browser does not stop the engine. Stopping the Terminal running `START_AGENT_TRADER.command` stops the engine and both local web servers.
