from datetime import datetime, timedelta, timezone

from lmc_agent_trader.connection_status import derive_connection_status


def test_mock_provider_never_claims_schwab_connection():
    status = derive_connection_status(
        provider="mock",
        credentials_present=True,
        token_present=True,
    )
    assert status.provider_label == "DATA: MOCK"
    assert status.oauth_label == "OAUTH: NOT USED"


def test_credentials_and_token_do_not_equal_validated_connection():
    status = derive_connection_status(
        provider="schwab",
        credentials_present=True,
        token_present=True,
    )
    assert status.provider_label == "DATA: SCHWAB PENDING"
    assert status.oauth_label == "OAUTH: TOKEN PRESENT"
    assert status.provider_tone == "gold"


def test_recent_success_marks_schwab_connected():
    now = datetime(2026, 8, 5, 16, 0, tzinfo=timezone.utc)
    status = derive_connection_status(
        provider="schwab",
        credentials_present=True,
        token_present=True,
        last_success_utc=(now - timedelta(seconds=45)).isoformat(),
        poll_seconds=60,
        now=now,
    )
    assert status.provider_label == "DATA: SCHWAB CONNECTED"
    assert status.oauth_label == "OAUTH: VALIDATED"
    assert status.provider_tone == "green"


def test_newer_error_overrides_old_success():
    now = datetime(2026, 8, 5, 16, 0, tzinfo=timezone.utc)
    status = derive_connection_status(
        provider="schwab",
        credentials_present=True,
        token_present=True,
        last_success_utc=(now - timedelta(minutes=2)).isoformat(),
        last_error_utc=(now - timedelta(seconds=10)).isoformat(),
        now=now,
    )
    assert status.provider_label == "DATA: SCHWAB ERROR"
    assert status.oauth_label == "OAUTH: CHECK"
    assert status.provider_tone == "red"


def test_newer_success_clears_older_error_state():
    now = datetime(2026, 8, 18, 11, 30, tzinfo=timezone.utc)
    status = derive_connection_status(
        provider="schwab",
        credentials_present=True,
        token_present=True,
        last_success_utc=(now - timedelta(seconds=1)).isoformat(),
        last_error_utc=(now - timedelta(minutes=20)).isoformat(),
        poll_seconds=60,
        now=now,
    )
    assert status.provider_label == "DATA: SCHWAB CONNECTED"
    assert status.oauth_label == "OAUTH: VALIDATED"
    assert status.provider_tone == "green"
