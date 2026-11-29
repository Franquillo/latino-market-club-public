#!/usr/bin/env python3
"""Fail CI if private runtime material or obvious credentials are tracked."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_KEEP = {
    "data/tokens/.gitkeep",
    "data/logs/.gitkeep",
    "data/snapshots/.gitkeep",
    "data/profiles/.gitkeep",
    "data/runtime/.gitkeep",
}
PRIVATE_PREFIXES = (
    "data/tokens/",
    "data/logs/",
    "data/snapshots/",
    "data/profiles/",
    "data/runtime/",
)
FORBIDDEN_NAMES = {".env", "secrets.toml"}
FORBIDDEN_SUFFIXES = (
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3",
    ".pem", ".key", ".p12", ".pfx",
)

ENV_SECRET_KEYS = {
    "SCHWAB_APP_SECRET",
    "SCHWAB_APP_KEY",
    "SCHWAB_ACCOUNT_HASH",
    "LIVE_UNLOCK_PHRASE",
}



def tracked_files() -> list[str]:
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT, stderr=subprocess.DEVNULL
        )
        return [p for p in out.decode().split("\0") if p]
    except Exception:
        # CI always has git; this fallback makes the check useful in extracted release trees too.
        ignored = {".git", ".venv", "venv", "__pycache__", ".pytest_cache"}
        return [
            p.relative_to(ROOT).as_posix()
            for p in ROOT.rglob("*")
            if p.is_file() and not any(part in ignored for part in p.relative_to(ROOT).parts)
        ]


def main() -> int:
    failures: list[str] = []
    files = tracked_files()

    for rel in files:
        posix = PurePosixPath(rel)
        if rel in ALLOWED_KEEP:
            continue
        if posix.name in FORBIDDEN_NAMES:
            failures.append(f"private credential file tracked: {rel}")
        if rel.endswith(FORBIDDEN_SUFFIXES):
            failures.append(f"private/key/database artifact tracked: {rel}")
        if any(rel.startswith(prefix) for prefix in PRIVATE_PREFIXES):
            failures.append(f"runtime/private data tracked: {rel}")
        if rel == "docs/Schwab_Trader_API_Market_Data_Reference_v5.docx":
            failures.append(f"third-party reference document tracked: {rel}")

        path = ROOT / rel
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in data or len(data) > 2_000_000:
            continue
        text = data.decode("utf-8", errors="ignore")
        # Environment templates may name secrets, but those values must remain empty.
        if posix.name.startswith(".env"):
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() in ENV_SECRET_KEYS and value.strip():
                    failures.append(f"populated secret in environment file: {rel}:{key.strip()}")

    if failures:
        print("Repository hygiene check FAILED:")
        for failure in sorted(set(failures)):
            print(f" - {failure}")
        return 1

    print(f"Repository hygiene check passed ({len(files)} tracked/candidate files inspected).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
