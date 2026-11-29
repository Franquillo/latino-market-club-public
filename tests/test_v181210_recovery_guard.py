from pathlib import Path


def test_setup_does_not_ignore_migration_failure():
    text = Path("SETUP_AND_START.command").read_text()
    assert "bash scripts/migrate_from_previous.sh || true" not in text
    assert "bash scripts/migrate_from_previous.sh" in text


def test_migration_requires_verified_historical_counts():
    text = Path("scripts/migrate_from_previous.sh").read_text()
    assert "VERIFIED historical recovery" in text
    assert "Historical recovery verification failed" in text
    assert 'CURRENT_VERSION="1.8.12.14"' in text


def test_realtime_footer_is_not_stale():
    text = Path("app.py").read_text()
    assert "v1.8.12.2 REALTIME STREAMER" not in text
    assert "v1.8.12.14 REALTIME STREAMER" in text


def test_compactor_source_compiles():
    import py_compile
    py_compile.compile("scripts/compact_research_db.py", doraise=True)


def test_setup_bootstraps_before_migration():
    text = Path("SETUP_AND_START.command").read_text()
    assert text.index("bash scripts/bootstrap.sh") < text.index("bash scripts/migrate_from_previous.sh")
    assert "source .venv/bin/activate" in text


def test_migration_prefers_release_virtualenv():
    text = Path("scripts/migrate_from_previous.sh").read_text()
    assert 'TARGET_DIR/.venv/bin/python' in text


def test_migration_forces_schwab_provider_when_credentials_exist():
    text = Path("scripts/migrate_from_previous.sh").read_text()
    assert 'current["BROKER_PROVIDER"] = "schwab"' in text
    assert 'current["TRADING_MODE"] = "SIMULATED"' in text


def test_realtime_launcher_refuses_mock_provider():
    text = Path("scripts/start_realtime_suite.sh").read_text()
    assert 'if [[ "$PROVIDER" != "schwab" ]]' in text
    assert "will NOT start on mock market data" in text
