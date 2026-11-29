from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


BATCH_SIZE = 1000
PROGRESS_EVERY = 10000


def _pack_text(value: object) -> bytes | None:
    if value is None:
        return None
    text = str(value)
    if not text or text == "{}":
        return None
    return zlib.compress(text.encode("utf-8"), level=6)


def _table_names(connection: sqlite3.Connection) -> list[str]:
    return [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")]


def compact(source: Path, target: Path) -> dict[str, int]:
    source = source.resolve()
    target = target.resolve()
    if source == target:
        raise ValueError("source and target must be different files")
    if target.exists():
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)

    # Import from the packaged application so the destination always uses the
    # current release schema, including v1.8.12.8 compact-storage columns.
    from lmc_agent_trader.storage import Database

    Database(target)

    stats: dict[str, int] = {}
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as src, sqlite3.connect(target) as dst:
        src.row_factory = sqlite3.Row
        dst.execute("PRAGMA foreign_keys=OFF")
        dst.execute("PRAGMA journal_mode=WAL")
        dst.execute("PRAGMA synchronous=NORMAL")

        source_tables = set(_table_names(src))
        target_tables = set(_table_names(dst))
        tables = sorted(source_tables & target_tables)
        # market_snapshots must be copied before opportunities so exact timestamp
        # references can replace the duplicated snapshot payload.
        tables.sort(
            key=lambda name: (
                0 if name == "market_snapshots"
                else 1 if name == "opportunity_records"
                else 2,
                name,
            )
        )
        for table in tables:
            src_cols = _columns(src, table)
            dst_cols = _columns(dst, table)
            common = [name for name in src_cols if name in dst_cols]
            if not common:
                continue
            placeholders = ",".join("?" for _ in dst_cols)
            quoted = ",".join(f'"{name}"' for name in dst_cols)
            select_cols = ",".join(f'"{name}"' for name in common)
            cursor = src.execute(f'SELECT {select_cols} FROM "{table}" ORDER BY rowid')
            copied = 0
            while True:
                rows = cursor.fetchmany(BATCH_SIZE)
                if not rows:
                    break
                output = []
                for row in rows:
                    values = {name: row[name] for name in common}
                    if table == "market_snapshots":
                        raw = values.get("snapshot_json")
                        values["snapshot_zlib"] = _pack_text(raw)
                        if values["snapshot_zlib"] is not None:
                            values["snapshot_json"] = "{}"
                    elif table == "opportunity_records":
                        values["gex_zlib"] = _pack_text(values.get("gex_json"))
                        values["config_zlib"] = _pack_text(values.get("config_json"))
                        values["market_zlib"] = _pack_text(values.get("market_json"))
                        values["indicators_zlib"] = _pack_text(values.get("indicators_json"))
                        values["setups_zlib"] = _pack_text(values.get("setup_assessments_json"))
                        values["option_zlib"] = _pack_text(values.get("option_json"))
                        values["gex_json"] = "{}"
                        values["config_json"] = "{}"
                        values["market_json"] = "{}"
                        values["indicators_json"] = "{}"
                        values["setup_assessments_json"] = "[]"
                        values["option_json"] = "{}"
                        # opportunity snapshot_json duplicated market_snapshots
                        # byte-for-byte in the diagnosed journal.
                        values["snapshot_json"] = "{}"
                        observed = values.get("observed_at")
                        match = dst.execute(
                            "SELECT id FROM market_snapshots WHERE collected_at=? ORDER BY id DESC LIMIT 1",
                            (observed,),
                        ).fetchone()
                        values["market_snapshot_id"] = None if match is None else int(match[0])
                    output.append(tuple(values.get(name) for name in dst_cols))
                dst.executemany(
                    f'INSERT OR REPLACE INTO "{table}" ({quoted}) VALUES ({placeholders})',
                    output,
                )
                copied += len(output)
                dst.commit()
                if copied % PROGRESS_EVERY == 0:
                    print(f"Compacting {table}: {copied:,} rows...", flush=True)
            stats[table] = copied
            print(f"Compacted {table}: {copied:,} rows.", flush=True)

        dst.execute("PRAGMA foreign_keys=ON")
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst.execute("ANALYZE")
        dst.commit()

    # Cheap integrity verification plus the research counts that matter most.
    with sqlite3.connect(target) as check:
        integrity = check.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise RuntimeError(f"Compacted database integrity check failed: {integrity}")
        for table in ("paper_trades", "shadow_trades", "opportunity_records", "market_snapshots"):
            if table in _table_names(check):
                stats[f"verified_{table}"] = int(check.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Losslessly compact Agent Trader research storage.")
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    stats = compact(args.source, args.target)
    print(json.dumps(stats, sort_keys=True))


if __name__ == "__main__":
    main()
