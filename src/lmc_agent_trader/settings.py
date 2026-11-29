from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .enums import TradingMode


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, str(default)).strip().lower()
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_name: str
    app_env: str
    log_level: str
    broker_provider: str
    trading_mode: TradingMode
    schwab_app_key: str
    schwab_app_secret: str
    schwab_callback_url: str
    schwab_token_path: Path
    schwab_account_hash: str
    enable_live_trading: bool
    live_unlock_phrase: str
    database_path: Path
    risk_config_path: Path
    strategy_config_path: Path
    data_config_path: Path
    option_config_path: Path
    gex_config_path: Path
    simulation_config_path: Path
    realtime_config_path: Path
    realtime_state_path: Path
    snapshot_directory: Path
    shadow_poll_seconds: int

    @classmethod
    def from_env(cls) -> "Settings":
        mode_raw = os.getenv("TRADING_MODE", "SHADOW").strip().upper()
        try:
            mode = TradingMode(mode_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid TRADING_MODE: {mode_raw}") from exc

        callback = os.getenv(
            "SCHWAB_CALLBACK_URL", "https://127.0.0.1:8182"
        ).strip()
        if not callback.startswith("https://127.0.0.1:"):
            raise ValueError(
                "SCHWAB_CALLBACK_URL must use the exact local HTTPS callback "
                "registered in the Schwab app."
            )

        live_enabled = _env_bool("ENABLE_LIVE_TRADING", False)
        if mode is TradingMode.LIVE and not live_enabled:
            raise ValueError(
                "LIVE mode is locked. Set TRADING_MODE=SHADOW or SIMULATED."
            )

        def resolve_path(env_name: str, default: str) -> Path:
            value = Path(os.getenv(env_name, default)).expanduser()
            return value if value.is_absolute() else PROJECT_ROOT / value

        return cls(
            app_name=os.getenv("APP_NAME", "Latino Market Club — Agent Trader"),
            app_env=os.getenv("APP_ENV", "development"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            broker_provider=os.getenv("BROKER_PROVIDER", "mock").strip().lower(),
            trading_mode=mode,
            schwab_app_key=os.getenv("SCHWAB_APP_KEY", "").strip(),
            schwab_app_secret=os.getenv("SCHWAB_APP_SECRET", "").strip(),
            schwab_callback_url=callback,
            schwab_token_path=resolve_path(
                "SCHWAB_TOKEN_PATH", "data/tokens/schwab_token.json"
            ),
            schwab_account_hash=os.getenv("SCHWAB_ACCOUNT_HASH", "").strip(),
            enable_live_trading=live_enabled,
            live_unlock_phrase=os.getenv("LIVE_UNLOCK_PHRASE", "").strip(),
            database_path=resolve_path(
                "DATABASE_PATH", "data/lmc_agent_trader.db"
            ),
            risk_config_path=resolve_path(
                "RISK_CONFIG_PATH", "config/risk.json"
            ),
            strategy_config_path=resolve_path(
                "STRATEGY_CONFIG_PATH", "config/strategy.json"
            ),
            data_config_path=resolve_path(
                "DATA_CONFIG_PATH", "config/data.json"
            ),
            option_config_path=resolve_path(
                "OPTION_CONFIG_PATH", "config/options.json"
            ),
            gex_config_path=resolve_path(
                "GEX_CONFIG_PATH", "config/gex.json"
            ),
            simulation_config_path=resolve_path(
                "SIMULATION_CONFIG_PATH", "config/simulation.json"
            ),
            realtime_config_path=resolve_path(
                "REALTIME_CONFIG_PATH", "config/realtime.json"
            ),
            realtime_state_path=resolve_path(
                "REALTIME_STATE_PATH", "data/runtime/realtime_state.json"
            ),
            snapshot_directory=resolve_path(
                "SNAPSHOT_DIRECTORY", "data/snapshots"
            ),
            shadow_poll_seconds=max(30, int(os.getenv("SHADOW_POLL_SECONDS", "60"))),
        )

    @property
    def schwab_credentials_present(self) -> bool:
        return bool(self.schwab_app_key and self.schwab_app_secret)

    @property
    def schwab_token_present(self) -> bool:
        return self.schwab_token_path.exists()
