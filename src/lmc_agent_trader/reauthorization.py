from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable


def launch_schwab_reauthorization(
    project_root: Path,
    *,
    platform: str | None = None,
    popen: Callable[..., object] | None = None,
) -> tuple[bool, str]:
    """Open the guarded local Schwab OAuth workflow on the macOS host."""
    command_path = Path(project_root) / "REAUTHORIZE_SCHWAB.command"
    if not command_path.exists():
        return False, "REAUTHORIZE_SCHWAB.command is missing from this installation."

    current_platform = platform if platform is not None else sys.platform
    if current_platform != "darwin":
        return False, "The in-app launcher is available on macOS only. Run REAUTHORIZE_SCHWAB.command manually."

    launcher = popen or subprocess.Popen
    try:
        launcher(
            ["open", "-a", "Terminal", str(command_path)],
            cwd=str(Path(project_root)),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        return False, f"Could not open the Schwab authorization workflow: {exc}"

    return True, (
        "Schwab re-authorization opened in Terminal on this Mac. Complete the Schwab login/approval there. "
        "The workflow will pause the realtime engine, validate the new token with a QQQ quote, and restart the engine automatically."
    )
