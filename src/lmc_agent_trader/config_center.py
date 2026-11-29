from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import load_json, save_json

CONFIG_NAMES = ("risk", "simulation", "options", "strategy", "gex", "data")
PROFILE_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ProfileSummary:
    name: str
    description: str
    updated_at: str
    path: Path


def config_paths(project_root: Path) -> dict[str, Path]:
    return {name: project_root / "config" / f"{name}.json" for name in CONFIG_NAMES}


def load_bundle(project_root: Path) -> dict[str, dict[str, Any]]:
    return {name: load_json(path) for name, path in config_paths(project_root).items()}


def save_bundle(project_root: Path, bundle: dict[str, dict[str, Any]]) -> None:
    errors = validate_bundle(bundle)
    if errors:
        raise ValueError("Invalid configuration: " + " | ".join(errors))
    for name, path in config_paths(project_root).items():
        if name not in bundle or not isinstance(bundle[name], dict):
            raise ValueError(f"Configuration bundle is missing {name}")
        save_json(path, bundle[name])


def factory_defaults_root(project_root: Path) -> Path:
    return project_root / "config" / "factory_defaults"


def load_factory_bundle(project_root: Path) -> dict[str, dict[str, Any]]:
    root = factory_defaults_root(project_root)
    return {name: load_json(root / f"{name}.json") for name in CONFIG_NAMES}


def profiles_root(project_root: Path) -> Path:
    root = project_root / "data" / "profiles"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9 _.-]+", "", str(name)).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        raise ValueError("Profile name cannot be empty")
    if len(cleaned) > 60:
        raise ValueError("Profile name must be 60 characters or fewer")
    return cleaned


def _profile_path(project_root: Path, name: str) -> Path:
    safe = _safe_name(name)
    filename = re.sub(r"\s+", "_", safe.lower()) + ".json"
    return profiles_root(project_root) / filename


def profile_document(name: str, description: str, bundle: dict[str, dict[str, Any]]) -> dict[str, Any]:
    errors = validate_bundle(bundle)
    if errors:
        raise ValueError("Cannot save invalid profile: " + " | ".join(errors))
    now = datetime.now(timezone.utc).isoformat()
    return {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "name": _safe_name(name),
        "description": str(description).strip(),
        "updated_at": now,
        "configs": deepcopy(bundle),
    }


def save_profile(
    project_root: Path,
    name: str,
    description: str,
    bundle: dict[str, dict[str, Any]],
) -> Path:
    document = profile_document(name, description, bundle)
    path = _profile_path(project_root, document["name"])
    save_json(path, document)
    return path


def list_profiles(project_root: Path) -> list[ProfileSummary]:
    summaries: list[ProfileSummary] = []
    for path in sorted(profiles_root(project_root).glob("*.json")):
        try:
            document = load_json(path)
            name = str(document.get("name") or path.stem)
            summaries.append(
                ProfileSummary(
                    name=name,
                    description=str(document.get("description", "")),
                    updated_at=str(document.get("updated_at", "")),
                    path=path,
                )
            )
        except Exception:
            continue
    return sorted(summaries, key=lambda item: item.name.lower())


def load_profile(project_root: Path, name: str) -> dict[str, Any]:
    path = _profile_path(project_root, name)
    document = load_json(path)
    return normalize_profile_document(document)


def delete_profile(project_root: Path, name: str) -> None:
    path = _profile_path(project_root, name)
    if path.exists():
        path.unlink()


def export_profile_bytes(project_root: Path, name: str) -> bytes:
    document = load_profile(project_root, name)
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def import_profile_bytes(project_root: Path, raw: bytes, override_name: str | None = None) -> Path:
    try:
        document = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Uploaded profile is not valid UTF-8 JSON") from exc
    document = normalize_profile_document(document)
    name = override_name.strip() if override_name and override_name.strip() else str(document["name"])
    return save_profile(
        project_root,
        name=name,
        description=str(document.get("description", "Imported profile")),
        bundle=document["configs"],
    )


def normalize_profile_document(document: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ValueError("Profile root must be a JSON object")
    configs = document.get("configs")
    if not isinstance(configs, dict):
        # Allow importing a raw bundle for convenience.
        if all(name in document for name in CONFIG_NAMES):
            configs = {name: document[name] for name in CONFIG_NAMES}
        else:
            raise ValueError("Profile is missing the configs object")
    errors = validate_bundle(configs)
    if errors:
        raise ValueError("Invalid profile: " + " | ".join(errors))
    return {
        "schema_version": int(document.get("schema_version", PROFILE_SCHEMA_VERSION)),
        "name": _safe_name(str(document.get("name", "Imported Profile"))),
        "description": str(document.get("description", "")),
        "updated_at": str(document.get("updated_at", datetime.now(timezone.utc).isoformat())),
        "configs": deepcopy(configs),
    }


def apply_profile(project_root: Path, name: str) -> dict[str, dict[str, Any]]:
    document = load_profile(project_root, name)
    bundle = document["configs"]
    save_bundle(project_root, bundle)
    return bundle


def validate_bundle(bundle: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(bundle, dict):
        return ["Configuration bundle must be an object"]
    for name in CONFIG_NAMES:
        if not isinstance(bundle.get(name), dict):
            errors.append(f"Missing configuration section: {name}")
    if errors:
        return errors

    risk = bundle["risk"]
    simulation = bundle["simulation"]
    options = bundle["options"]
    strategy = bundle["strategy"]
    gex = bundle["gex"]
    data = bundle["data"]

    def positive(section: dict[str, Any], key: str, label: str, allow_zero: bool = False) -> None:
        value = section.get(key)
        try:
            number = float(value)
        except (TypeError, ValueError):
            errors.append(f"{label} must be numeric")
            return
        if number < 0 if allow_zero else number <= 0:
            errors.append(f"{label} must be {'zero or greater' if allow_zero else 'greater than zero'}")

    positive(risk, "max_contracts_per_trade", "Max contracts per trade")
    positive(risk, "max_open_positions", "Max open positions")
    positive(risk, "max_risk_per_trade_dollars", "Max risk per trade")
    positive(risk, "max_daily_loss_dollars", "Max daily loss")
    positive(risk, "max_weekly_loss_dollars", "Max weekly loss")
    if bool(risk.get("green_day_protection_enabled", True)):
        positive(risk, "green_day_activation_pnl_dollars", "Green Day activation P&L")
        positive(risk, "green_day_activation_single_trade_r", "Green Day single-trade R activation")
        positive(risk, "green_day_max_losses_since_peak", "Green Day losses-since-peak limit")
        positive(risk, "green_day_min_peak_pnl_for_giveback", "Green Day minimum peak P&L")
    positive(simulation, "contracts_per_trade", "Contracts per trade")
    positive(simulation, "managed_daily_trade_limit", "Managed daily trade limit")
    positive(simulation, "normal_daily_trade_limit", "Legacy normal daily trade limit")
    positive(simulation, "extended_daily_trade_limit", "Legacy extended daily trade limit")
    positive(simulation, "shadow_contracts_per_trade", "Shadow contracts per trade")
    positive(simulation, "shadow_max_hold_minutes", "Shadow maximum hold minutes")
    positive(options, "max_premium_dollars", "Maximum option premium")
    positive(options, "max_spread_dollars", "Maximum option spread")
    positive(options, "max_spread_percent", "Maximum option spread percent")
    positive(options, "max_option_quote_age_seconds", "Maximum option quote age")
    positive(data, "minimum_candles", "Minimum candle count")
    positive(gex, "contract_multiplier", "GEX contract multiplier")
    positive(simulation, "defense_current_bid_buffer_r", "Defense current-bid buffer R", allow_zero=True)

    try:
        if int(simulation.get("contracts_per_trade", 0)) > int(risk.get("max_contracts_per_trade", 0)):
            errors.append("Contracts per trade cannot exceed the hard max contracts per trade")
        managed_limit = int(simulation.get("managed_daily_trade_limit", simulation.get("extended_daily_trade_limit", 0)))
        if int(simulation.get("extended_daily_trade_limit", managed_limit)) < int(simulation.get("normal_daily_trade_limit", managed_limit)):
            errors.append("Legacy extended daily trade limit cannot be below the legacy normal daily trade limit")
        if int(risk.get("max_trades_per_day", 0)) < managed_limit:
            errors.append("Risk max trades per day cannot be below the managed daily trade limit")
        if int(simulation.get("shadow_contracts_per_trade", 0)) > int(risk.get("max_contracts_per_trade", 0)):
            errors.append("Shadow contracts per trade cannot exceed the hard max contracts per trade")
        if float(risk.get("max_daily_loss_dollars", 0)) <= float(risk.get("max_risk_per_trade_dollars", 0)):
            errors.append("Max daily loss must be greater than max risk per trade")
        if float(risk.get("max_weekly_loss_dollars", 0)) < float(risk.get("max_daily_loss_dollars", 0)):
            errors.append("Max weekly loss cannot be below max daily loss")
        if bool(risk.get("green_day_protection_enabled", True)):
            giveback = float(risk.get("green_day_max_peak_giveback_fraction", 0.30))
            if not 0 < giveback < 1:
                errors.append("Green Day peak giveback fraction must be between 0 and 1")
        standard_rsi = float(simulation.get("anti_chase_rsi_threshold", 72.0))
        confirm_rsi = float(simulation.get("anti_chase_1m_confirmation_rsi_threshold", 70.0))
        trend_rsi = float(simulation.get("anti_chase_trend_reset_2m_rsi_threshold", 80.0))
        trend_confirm = float(simulation.get("anti_chase_trend_reset_1m_rsi_threshold", 75.0))
        if not all(50 <= value <= 99 for value in (standard_rsi, confirm_rsi, trend_rsi, trend_confirm)):
            errors.append("Anti-chase RSI thresholds must be between 50 and 99")
        if float(simulation.get("anti_chase_trend_reset_extension_atr", 1.0)) <= 0:
            errors.append("Trend/retest anti-chase extension must be greater than zero")
        if float(options.get("min_abs_delta", 0)) > float(options.get("max_abs_delta", 0)):
            errors.append("Minimum delta cannot exceed maximum delta")
        watch = float(strategy.get("watch_score", 0))
        entry = float(strategy.get("minimum_entry_score", 0))
        strong = float(strategy.get("strong_entry_score", 0))
        if not (0 <= watch <= entry <= strong <= 100):
            errors.append("Scores must satisfy 0 ≤ Watch ≤ Entry ≤ Strong ≤ 100")
        brain_floor = float(strategy.get("market_brain_minimum_entry_score", watch))
        if not 0 <= brain_floor <= 100:
            errors.append("Market brain entry context floor must be between 0 and 100")
        reversal_confirmations = int(strategy.get("market_brain_reversal_confirmations", 2))
        if not 1 <= reversal_confirmations <= 5:
            errors.append("Market brain reversal confirmations must be between 1 and 5")
        structure_buffer = float(strategy.get("market_brain_structure_buffer_atr", 0.10))
        if not 0 <= structure_buffer <= 1:
            errors.append("Market brain structure buffer must be between 0 and 1 ATR")
        structure_age = float(strategy.get("market_brain_structure_max_age_minutes", 30.0))
        if not 5 <= structure_age <= 240:
            errors.append("Market brain structure max age must be between 5 and 240 minutes")
        range_entry_floor = float(strategy.get("range_directional_entry_floor", 90.0))
        range_confidence_cap = float(strategy.get("range_directional_confidence_cap", 79.0))
        if not 0 <= range_entry_floor <= 100:
            errors.append("Range directional entry floor must be between 0 and 100")
        if not 0 <= range_confidence_cap <= 100:
            errors.append("Range directional confidence cap must be between 0 and 100")
        caution = float(simulation.get("defense_caution_score", 25))
        defensive = float(simulation.get("defense_defensive_score", 45))
        protect = float(simulation.get("defense_protect_score", 65))
        defense_exit = float(simulation.get("defense_exit_score", 82))
        if not (0 <= caution < defensive < protect < defense_exit <= 100):
            errors.append("Defense scores must satisfy Caution < Tighten < Protect < Exit, all between 0 and 100")
        for key in ("ema_pullback_call_2m_rsi_max", "ema_pullback_call_5m_rsi_max", "ema_pullback_put_2m_rsi_min", "ema_pullback_put_5m_rsi_min"):
            value = float(strategy.get(key, 50))
            if not 0 < value < 100:
                errors.append(f"{key} must be between 0 and 100")
    except (TypeError, ValueError):
        errors.append("One or more numeric settings contain invalid values")

    for label, key in (("Entry start", "entry_start_et"), ("Entry cutoff", "entry_cutoff_et")):
        value = str(risk.get(key, ""))
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is None:
            errors.append(f"{label} must use 24-hour HH:MM format")

    allowed_dtes = options.get("allowed_dtes")
    if not isinstance(allowed_dtes, list) or not allowed_dtes:
        errors.append("Allowed DTEs must be a non-empty list")
    elif any(not isinstance(value, int) or value < 0 for value in allowed_dtes):
        errors.append("Allowed DTEs must contain non-negative integers")

    health_symbols = data.get("market_health_symbols")
    if not isinstance(health_symbols, list) or not health_symbols:
        errors.append("Market health symbols must be a non-empty list")

    ladder = simulation.get("profit_lock_ladder", [])
    if simulation.get("profit_lock_enabled", True):
        if not isinstance(ladder, list) or not ladder:
            errors.append("Profit-lock ladder must contain at least one rule when enabled")
        else:
            enabled_rows = [row for row in ladder if isinstance(row, dict) and row.get("enabled", True)]
            triggers: list[float] = []
            for index, row in enumerate(enabled_rows, start=1):
                try:
                    trigger = float(row.get("trigger_r"))
                    triggers.append(trigger)
                    lock_mode = str(row.get("lock", "lock_r"))
                    if lock_mode not in {"fee_adjusted_breakeven", "lock_r"}:
                        errors.append(f"Profit-lock row {index} has an invalid action")
                    if lock_mode == "lock_r":
                        lock_r = float(row.get("lock_r", 0))
                        if lock_r > trigger:
                            errors.append(f"Profit-lock row {index} locks more R than its trigger")
                except (TypeError, ValueError):
                    errors.append(f"Profit-lock row {index} has invalid numeric values")
            if triggers != sorted(triggers) or len(triggers) != len(set(triggers)):
                errors.append("Profit-lock triggers must increase without duplicates")

    setups = strategy.get("entry_setups", {})
    if simulation.get("entry_library_enabled", False) and not simulation.get("trend_follow_entry_enabled", True):
        if not isinstance(setups, dict) or not any(bool(value) for value in setups.values()):
            errors.append("Enable chart-trend entry or at least one optional named entry setup")
    try:
        trend_min = int(simulation.get("trend_follow_min_aligned_timeframes", 2))
        if trend_min not in {2, 3}:
            errors.append("Trend-follow alignment must require 2 or 3 execution timeframes")
    except (TypeError, ValueError):
        errors.append("Trend-follow alignment must be an integer")

    weights = options.get("score_weights", {})
    if not isinstance(weights, dict) or not weights:
        errors.append("Option score weights must be an object")
    else:
        try:
            total = sum(float(value) for value in weights.values())
            if total <= 0:
                errors.append("Option score weights must total more than zero")
        except (TypeError, ValueError):
            errors.append("Option score weights must be numeric")

    return errors
