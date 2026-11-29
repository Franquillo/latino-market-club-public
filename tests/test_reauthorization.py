from __future__ import annotations

from pathlib import Path

from lmc_agent_trader.reauthorization import launch_schwab_reauthorization


def test_launcher_requires_command(tmp_path: Path) -> None:
    ok, message = launch_schwab_reauthorization(tmp_path, platform="darwin", popen=lambda *a, **k: None)
    assert ok is False
    assert "missing" in message.lower()


def test_launcher_is_macos_guarded(tmp_path: Path) -> None:
    command = tmp_path / "REAUTHORIZE_SCHWAB.command"
    command.write_text("#!/usr/bin/env bash\n")
    ok, message = launch_schwab_reauthorization(tmp_path, platform="linux", popen=lambda *a, **k: None)
    assert ok is False
    assert "macOS" in message


def test_launcher_opens_guarded_command_in_terminal(tmp_path: Path) -> None:
    command = tmp_path / "REAUTHORIZE_SCHWAB.command"
    command.write_text("#!/usr/bin/env bash\n")
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return object()

    ok, message = launch_schwab_reauthorization(tmp_path, platform="darwin", popen=fake_popen)
    assert ok is True
    assert "pause the realtime engine" in message
    assert calls[0][0][:3] == ["open", "-a", "Terminal"]
    assert calls[0][0][3] == str(command)
    assert calls[0][1]["start_new_session"] is True


def test_reauthorization_command_coordinates_engine_and_validation() -> None:
    root = Path(__file__).resolve().parents[1]
    text = (root / "REAUTHORIZE_SCHWAB.command").read_text()
    assert "pause_realtime_engine" in text
    assert "connect_schwab.py --force" in text
    assert "check_schwab_auth.py" in text
    assert "restart_realtime_engine" in text
    assert "realtime_engine.pid" in text
