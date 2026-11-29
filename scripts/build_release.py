from __future__ import annotations

import argparse
import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path

VERSION = "1.8.12.14"
PACKAGE_NAME = f"latino-market-club-agent-trader-v{VERSION}"

EXCLUDED_PARTS = {
    ".env",
    ".git",
    ".coverage",
    "secrets.toml",
    ".venv",
    ".pytest_cache",
    ".pytest_tmp",
    "__pycache__",
    "__MACOSX",
    ".DS_Store",
    "MANIFEST.sha256",
}
EXCLUDED_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".zip",
    ".bak",
}


def allowed(relative: Path) -> bool:
    if any(part in EXCLUDED_PARTS or part.endswith(".egg-info") for part in relative.parts):
        return False
    if relative.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    if relative.name.endswith((".db-wal", ".db-shm")):
        return False
    if any(part.startswith(".env.") and part != ".env.example" for part in relative.parts):
        return False
    if relative.parts[0] == "data":
        return relative.name == ".gitkeep"
    if relative.parts[0] == "apps":
        return False
    return True


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(project_root: Path, output: Path) -> Path:
    project_root = project_root.resolve()
    output = output.resolve()
    with tempfile.TemporaryDirectory(prefix="lmc-release-") as temp:
        stage_root = Path(temp) / PACKAGE_NAME
        for source in project_root.rglob("*"):
            relative = source.relative_to(project_root)
            if not allowed(relative):
                continue
            target = stage_root / relative
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)

        manifest_lines = []
        for file_path in sorted(path for path in stage_root.rglob("*") if path.is_file()):
            relative = file_path.relative_to(stage_root)
            manifest_lines.append(f"{sha256(file_path)}  ./{relative.as_posix()}")
        (stage_root / "MANIFEST.sha256").write_text("\n".join(manifest_lines) + "\n")

        forbidden = [
            path.relative_to(stage_root).as_posix()
            for path in stage_root.rglob("*")
            if path.is_file()
            and path.name != "MANIFEST.sha256"
            and not allowed(path.relative_to(stage_root))
        ]
        if forbidden:
            raise RuntimeError("Forbidden release files detected: " + ", ".join(forbidden))

        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            output.unlink()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(stage_root.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(stage_root.parent).as_posix())

    with zipfile.ZipFile(output) as archive:
        bad = archive.testzip()
        if bad:
            raise RuntimeError(f"ZIP integrity failure: {bad}")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a sanitized Agent Trader release ZIP.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path.cwd().parent / f"{PACKAGE_NAME}.zip",
    )
    args = parser.parse_args()
    result = build(Path(__file__).resolve().parents[1], args.output)
    print(result)


if __name__ == "__main__":
    main()
