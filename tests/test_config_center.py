from __future__ import annotations

import json
from pathlib import Path

import pytest

from lmc_agent_trader.config_center import (
    apply_profile,
    export_profile_bytes,
    import_profile_bytes,
    list_profiles,
    load_bundle,
    load_profile,
    save_bundle,
    save_profile,
    validate_bundle,
)


def copy_config_tree(source: Path, destination: Path) -> None:
    (destination / "config").mkdir(parents=True)
    for name in ("risk", "simulation", "options", "strategy", "gex", "data"):
        (destination / "config" / f"{name}.json").write_text(
            (source / "config" / f"{name}.json").read_text(), encoding="utf-8"
        )


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_default_bundle_validates():
    bundle = load_bundle(project_root())
    assert validate_bundle(bundle) == []


def test_profile_roundtrip_and_apply(tmp_path: Path):
    copy_config_tree(project_root(), tmp_path)
    bundle = load_bundle(tmp_path)
    bundle["simulation"]["contracts_per_trade"] = 1
    bundle["risk"]["max_contracts_per_trade"] = 2
    path = save_profile(tmp_path, "Conservative", "One contract", bundle)
    assert path.exists()
    assert [item.name for item in list_profiles(tmp_path)] == ["Conservative"]
    document = load_profile(tmp_path, "Conservative")
    assert document["configs"]["simulation"]["contracts_per_trade"] == 1

    changed = load_bundle(tmp_path)
    changed["simulation"]["contracts_per_trade"] = 2
    save_bundle(tmp_path, changed)
    apply_profile(tmp_path, "Conservative")
    assert load_bundle(tmp_path)["simulation"]["contracts_per_trade"] == 1


def test_profile_export_import(tmp_path: Path):
    copy_config_tree(project_root(), tmp_path)
    bundle = load_bundle(tmp_path)
    save_profile(tmp_path, "Trend Day", "Test", bundle)
    raw = export_profile_bytes(tmp_path, "Trend Day")
    document = json.loads(raw)
    assert document["name"] == "Trend Day"

    imported_root = tmp_path / "imported"
    copy_config_tree(project_root(), imported_root)
    imported = import_profile_bytes(imported_root, raw, "Imported Trend")
    assert imported.exists()
    assert load_profile(imported_root, "Imported Trend")["description"] == "Test"


def test_invalid_profit_ladder_rejected():
    bundle = load_bundle(project_root())
    bundle["simulation"]["profit_lock_ladder"] = [
        {"enabled": True, "trigger_r": 2.0, "lock": "lock_r", "lock_r": 1.0},
        {"enabled": True, "trigger_r": 1.0, "lock": "lock_r", "lock_r": 0.5},
    ]
    errors = validate_bundle(bundle)
    assert any("triggers must increase" in item for item in errors)


def test_contracts_cannot_exceed_hard_limit():
    bundle = load_bundle(project_root())
    bundle["simulation"]["contracts_per_trade"] = 3
    bundle["risk"]["max_contracts_per_trade"] = 2
    errors = validate_bundle(bundle)
    assert any("cannot exceed" in item for item in errors)
