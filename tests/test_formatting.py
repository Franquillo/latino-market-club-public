from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

from lmc_agent_trader.formatting import (
    format_display_frame,
    format_duration,
    format_money,
    format_percent,
    format_r_multiple,
    human_date,
    human_datetime,
)


def test_human_date_and_datetime_use_long_month_names() -> None:
    assert human_date(date(2026, 8, 9)) == "August 9 2026"
    assert human_date("2026-08-09") == "August 9 2026"
    stamp = datetime(2026, 8, 9, 17, 58, 7, tzinfo=timezone.utc)
    assert human_datetime(stamp, include_seconds=True) == "August 9 2026 · 1:58:07 PM ET"


def test_money_percent_r_and_duration_formatting() -> None:
    assert format_money(157.456) == "$157.46"
    assert format_money(-43.2873) == "-$43.29"
    assert format_money(75.4, signed=True) == "+$75.40"
    assert format_percent(7.3829) == "7.38%"
    assert format_percent(7.3829, signed=True) == "+7.38%"
    assert format_r_multiple(1.48372) == "+1.48R"
    assert format_duration(847) == "14m 7s"


def test_display_frame_formats_without_mutating_raw_data() -> None:
    raw = pd.DataFrame(
        [
            {
                "opened_at": "2026-08-09T17:58:07+00:00",
                "realized_pnl": 157.456,
                "win_rate": 62.345,
                "realized_r_multiple": 1.48372,
                "held_minutes": 14.1167,
                "quantity": 2,
            }
        ]
    )
    displayed = format_display_frame(raw)
    assert displayed.loc[0, "opened_at"] == "August 9 2026 · 1:58:07 PM ET"
    assert displayed.loc[0, "realized_pnl"] == "+$157.46"
    assert displayed.loc[0, "win_rate"] == "62.35%"
    assert displayed.loc[0, "realized_r_multiple"] == "+1.48R"
    assert displayed.loc[0, "held_minutes"] == "14m 7s"
    assert displayed.loc[0, "quantity"] == "2"
    assert raw.loc[0, "realized_pnl"] == 157.456
