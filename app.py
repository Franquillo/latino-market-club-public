from __future__ import annotations

import html
import json
import logging
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from lmc_agent_trader.broker import MockBroker, SchwabBroker
from lmc_agent_trader.config import load_json
from lmc_agent_trader.connection_status import derive_connection_status
from lmc_agent_trader.data import MarketDataEngine, breakout_pressure_score, diagnose_option_selection, wall_status
from lmc_agent_trader.engine import TradingOrchestrator
from lmc_agent_trader.logging_setup import configure_logging
from lmc_agent_trader.market_clock import as_eastern
from lmc_agent_trader.formatting import (
    format_age_seconds,
    format_display_frame,
    format_duration,
    format_integer,
    format_money,
    format_number,
    format_percent,
    format_r_multiple,
    format_score,
    human_date,
    human_datetime,
    human_time,
)
from lmc_agent_trader.models import (
    AgentDecision,
    LiveMarketSnapshot,
    MarketContext,
    OptionCandidate,
    PaperEngineResult,
    PaperTrade,
)
from lmc_agent_trader.settings import Settings
from lmc_agent_trader.token_lifecycle import inspect_schwab_token
from lmc_agent_trader.reauthorization import launch_schwab_reauthorization
from lmc_agent_trader.review import (
    available_review_dates,
    build_complete_review_package,
    build_trade_review_charts,
    build_trade_review_html,
    build_trade_review_stats,
    load_trade_underlying_frame,
    plotly_config,
    preview_review_range,
    recorded_review_dates,
)
from lmc_agent_trader.simulation import PaperTradingEngine
from lmc_agent_trader.research import record_research_cycle
from lmc_agent_trader.storage import Database
from lmc_agent_trader.strategy import QQQBaselineStrategy, classify_market_regime, evaluate_entry_setups, evaluate_shadow_snapshot
from lmc_agent_trader.ui import render_configuration_center, render_research_lab

st.set_page_config(page_title="Latino Market Club — Agent Trader", page_icon="📈", layout="wide", initial_sidebar_state="collapsed")

_ORIGINAL_ST_DATAFRAME = st.dataframe

def _normalize_arrow_frame(data):
    if not isinstance(data, pd.DataFrame):
        return data
    frame = data.copy()
    for column in frame.columns:
        if str(frame[column].dtype) != "object":
            continue
        values = frame[column].tolist()
        needs_normalization = False
        observed = {type(value) for value in values if value is not None}
        if len(observed) > 1:
            needs_normalization = True
        for value in values:
            if value is None or isinstance(value, (str, int, float, bool, datetime, pd.Timestamp)):
                continue
            needs_normalization = True
            break
        if needs_normalization:
            def _clean(value):
                if value is None:
                    return None
                if isinstance(value, (datetime, pd.Timestamp)):
                    return value.isoformat()
                if isinstance(value, bytes):
                    return value.decode("utf-8", errors="ignore")
                if isinstance(value, (dict, list, tuple, set)):
                    try:
                        return json.dumps(value, default=str)
                    except TypeError:
                        return str(value)
                if isinstance(value, (str, int, float, bool)):
                    return value
                return str(value)
            frame[column] = frame[column].map(_clean)
    return format_display_frame(frame)


def _safe_dataframe(data=None, *args, **kwargs):
    class_name = getattr(getattr(data, "__class__", None), "__name__", "")
    if class_name == "Styler":
        return _ORIGINAL_ST_DATAFRAME(data, *args, **kwargs)
    return _ORIGINAL_ST_DATAFRAME(_normalize_arrow_frame(data), *args, **kwargs)

st.dataframe = _safe_dataframe

st.markdown(
    """
<style>
:root{
  --bg:#071019;--bg2:#0a1420;--panel:#101b29;--panel2:#162334;--border:#2b3a4e;
  --text:#eef4fb;--muted:#8fa0b4;--green:#36d96f;--gold:#e4b74c;--red:#ff625b;
  --blue:#59b0ff;--cyan:#5ee7ff;--shadow:0 12px 35px rgba(0,0,0,.28);--radius:18px;
}
html,body,[class*="css"]{font-family:Inter,-apple-system,BlinkMacSystemFont,"SF Pro Display","Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
.stApp{background:radial-gradient(circle at 20% -10%,#172338 0,transparent 38%),linear-gradient(135deg,var(--bg),var(--bg2));color:var(--text)}
header[data-testid="stHeader"]{height:0;background:transparent}
[data-testid="stToolbar"],[data-testid="stDecoration"],#MainMenu,footer{display:none!important}
[data-testid="stAppViewBlockContainer"]{max-width:1600px;padding:1.05rem 1.1rem 2.2rem}
.block-container{padding-top:.35rem!important}
div[data-testid="stVerticalBlock"]{gap:.72rem}
div[data-testid="stHorizontalBlock"]{gap:.78rem}
[data-testid="stWidgetLabel"]{color:var(--muted)!important;font-weight:750}
.stButton>button{border-radius:12px;min-height:2.7rem;font-weight:900;padding:.45rem 1rem;border:1px solid var(--border);background:#0d1723;color:var(--text);box-shadow:inset 0 1px 0 rgba(255,255,255,.025),0 8px 22px rgba(0,0,0,.20);transition:.18s ease}
.stButton>button:hover{border-color:#40536d;background:#132032;transform:translateY(-1px)}
.stButton>button[kind="primary"]{background:var(--green);color:#06110a;border-color:var(--green);box-shadow:0 10px 25px rgba(54,217,111,.18)}
.stButton>button[kind="primary"]:hover{background:#46e27c;color:#06110a}
.stTabs [data-baseweb="tab-list"]{gap:4px;border:1px solid var(--border);border-radius:16px;padding:6px;background:rgba(9,18,28,.88);box-shadow:var(--shadow);overflow-x:auto}
.stTabs [data-baseweb="tab"]{height:2.45rem;padding:0 13px;font-size:.78rem;font-weight:850;border-radius:11px;color:var(--muted)}
.stTabs [aria-selected="true"]{background:#172334!important;color:var(--text)!important}
.stTabs [data-baseweb="tab-highlight"]{display:none}
.stCaption,[data-testid="stCaptionContainer"]{color:var(--muted)!important}
div[data-testid="stDataFrame"]{border:1px solid var(--border);border-radius:16px;overflow:hidden;background:#0b1521;box-shadow:var(--shadow)}
div[data-testid="stExpander"]{border:1px solid var(--border);border-radius:16px;background:linear-gradient(180deg,var(--panel),#0d1723);box-shadow:var(--shadow)}
div[data-testid="stAlert"]{border-radius:14px;border:1px solid var(--border);background:linear-gradient(180deg,var(--panel),#0d1723);box-shadow:0 10px 26px rgba(0,0,0,.20)}

.fat-header{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:2px 0 10px}
.fat-badges{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.fat-badge{display:inline-flex;align-items:center;gap:7px;padding:8px 11px;border-radius:999px;border:1px solid var(--border);background:#0d1723;color:var(--text);font-size:.69rem;font-weight:900;white-space:nowrap;box-shadow:0 7px 18px rgba(0,0,0,.16)}
.fat-dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--muted)}
.fat-dot.green{background:var(--green);box-shadow:0 0 12px var(--green)}
.fat-dot.red{background:var(--red);box-shadow:0 0 10px rgba(255,98,91,.65)}
.fat-dot.gold{background:var(--gold);box-shadow:0 0 10px rgba(228,183,76,.55)}
.fat-banner{border:1px solid var(--border);border-left-width:5px;border-radius:15px;background:linear-gradient(180deg,var(--panel),#0d1723);padding:12px 14px;display:flex;justify-content:space-between;align-items:center;gap:12px;box-shadow:var(--shadow)}
.fat-banner.pass{border-left-color:var(--green)}.fat-banner.block{border-left-color:var(--red)}.fat-banner.wait{border-left-color:var(--gold)}
.fat-banner-title{font-weight:900;font-size:.86rem}.fat-banner-detail{color:var(--muted);font-size:.74rem;margin-top:3px;line-height:1.4}.fat-banner-side{color:var(--muted);font-size:.69rem;text-align:right;white-space:nowrap}
.fat-grid{display:grid;gap:10px}.fat-metrics{grid-template-columns:repeat(6,minmax(0,1fr))}
.fat-card{background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-radius:var(--radius);padding:15px 16px;min-height:108px;box-shadow:var(--shadow)}
.fat-card-label{color:var(--muted);font-size:.64rem;font-weight:900;text-transform:uppercase;letter-spacing:.09em}.fat-card-value{color:var(--text);font-size:1.48rem;line-height:1.05;font-weight:950;margin-top:8px}.fat-card-sub{color:var(--muted);font-size:.70rem;margin-top:7px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fat-green{color:var(--green)!important}.fat-gold{color:var(--gold)!important}.fat-red{color:var(--red)!important}.fat-blue{color:var(--blue)!important}
.fat-section-title{font-size:1.06rem;font-weight:950;margin:5px 0 7px}
.fat-checks{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}.fat-check{border:1px solid var(--border);border-radius:14px;padding:11px 12px;background:linear-gradient(180deg,var(--panel),#0d1723);box-shadow:0 8px 22px rgba(0,0,0,.18)}.fat-check.pass{border-left:4px solid var(--green)}.fat-check.block{border-left:4px solid var(--red)}.fat-check.info{border-left:4px solid var(--gold)}.fat-check-name{font-size:.73rem;font-weight:880}.fat-check-detail{color:var(--muted);font-size:.66rem;margin-top:5px;line-height:1.4}
.fat-decision-grid{display:grid;grid-template-columns:1.15fr 1fr 1fr;gap:10px}.fat-decision-box{background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-radius:15px;padding:14px;box-shadow:var(--shadow)}.fat-decision-label{font-size:.63rem;text-transform:uppercase;color:var(--muted);font-weight:900;letter-spacing:.08em}.fat-decision-value{font-size:1.28rem;font-weight:950;margin-top:7px}.fat-list{color:var(--muted);font-size:.72rem;line-height:1.5;margin-top:8px}
.fat-paper{display:grid;grid-template-columns:1.1fr 1.35fr repeat(5,.78fr);gap:9px;background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-left:5px solid var(--blue);border-radius:16px;padding:12px 14px;box-shadow:var(--shadow)}.fat-paper.open{border-left-color:var(--green)}.fat-paper.loss{border-left-color:var(--red)}.fat-paper-item{min-width:0}.fat-paper-label{font-size:.58rem;text-transform:uppercase;color:var(--muted);font-weight:900;letter-spacing:.07em}.fat-paper-value{font-size:.86rem;color:var(--text);font-weight:900;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

.lmc-logo{display:flex;align-items:center;gap:12px}.lmc-logo-mark{width:46px;height:46px;display:flex;align-items:center;justify-content:center;border-radius:14px;background:#0d1723;border:1px solid var(--border);box-shadow:var(--shadow)}.lmc-logo svg{display:block}.lmc-logo-title{font-size:1.72rem;line-height:1.03;font-weight:950;color:var(--text);letter-spacing:-.025em}.lmc-logo-subtitle{color:var(--muted);font-size:.75rem;margin-top:5px;max-width:760px;line-height:1.35}
.lmc-pill{display:inline-flex;align-items:center;gap:6px;padding:6px 10px;border-radius:999px;font-size:.66rem;font-weight:900;border:1px solid var(--border);background:#0d1723}.lmc-pill.green{color:#a4f6b4;border-color:rgba(54,217,111,.38);background:rgba(54,217,111,.12)}.lmc-pill.red{color:#ffc1be;border-color:rgba(255,98,91,.38);background:rgba(255,98,91,.12)}.lmc-pill.gold{color:#f7d690;border-color:rgba(228,183,76,.35);background:rgba(228,183,76,.12)}.lmc-pill.blue{color:#9bd4ff;border-color:rgba(89,176,255,.35);background:rgba(89,176,255,.12)}
.lmc-top-strip{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:5px 0 10px}.lmc-strip-card{display:grid;grid-template-columns:64px minmax(0,1fr);gap:13px;align-items:center;background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-radius:var(--radius);padding:15px 16px;min-height:116px;box-shadow:var(--shadow)}.lmc-strip-icon{width:52px;height:52px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:1px solid rgba(255,255,255,.08);background:radial-gradient(circle at 30% 30%,rgba(255,255,255,.06),rgba(255,255,255,.015))}.lmc-strip-eyebrow{display:flex;align-items:center;justify-content:space-between;gap:8px;color:var(--muted);font-size:.65rem;font-weight:900;text-transform:uppercase;letter-spacing:.08em}.lmc-strip-title{font-size:1.20rem;font-weight:950;color:var(--text);margin-top:7px}.lmc-strip-detail{color:var(--muted);font-size:.74rem;margin-top:5px;line-height:1.4}
.lmc-panel{background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-radius:var(--radius);padding:16px;box-shadow:var(--shadow)}.lmc-panel-tight{padding:14px}.lmc-section-kicker{font-size:.66rem;text-transform:uppercase;letter-spacing:.10em;color:var(--muted);font-weight:900}.lmc-hero-grid{display:grid;grid-template-columns:1.2fr .9fr;gap:18px;align-items:start}.lmc-hero-price{font-size:3.35rem;line-height:.95;font-weight:960;letter-spacing:-.04em;color:var(--text);margin-top:9px}.lmc-hero-caption{font-size:.82rem;color:var(--muted);margin-top:7px}.lmc-price-spark{padding-top:7px}.lmc-price-spark svg{width:100%;height:128px;display:block;filter:drop-shadow(0 0 18px rgba(54,217,111,.16))}
.lmc-split-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:14px}.lmc-focus-card{position:relative;border:1px solid #26364b;border-radius:14px;background:#0b1521;padding:13px 50px 13px 13px;min-height:105px}.lmc-focus-label{font-size:.63rem;text-transform:uppercase;color:var(--muted);font-weight:900;letter-spacing:.08em}.lmc-focus-value{font-size:1.18rem;font-weight:950;line-height:1.08;margin-top:7px}.lmc-focus-note{color:var(--muted);font-size:.72rem;margin-top:6px;line-height:1.4}.lmc-focus-icon{position:absolute;right:12px;bottom:13px;opacity:.95}
.lmc-card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;margin-bottom:9px}.lmc-score-big{font-size:2.05rem;line-height:1;font-weight:960}.lmc-list{color:var(--muted);font-size:.74rem;line-height:1.5}.lmc-divider{height:1px;background:var(--border);margin:13px 0 11px}.lmc-quick-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.lmc-mini-panel{position:relative;border:1px solid #26364b;border-radius:13px;background:#0b1521;padding:11px 74px 11px 12px;min-height:92px;overflow:hidden}.lmc-mini-label{font-size:.62rem;text-transform:uppercase;color:var(--muted);font-weight:900;letter-spacing:.08em}.lmc-mini-value{font-size:1.14rem;font-weight:950;line-height:1.08;margin-top:6px}.lmc-mini-note{font-size:.69rem;color:var(--muted);margin-top:5px;line-height:1.35}.lmc-mini-art{position:absolute;right:9px;bottom:9px;width:62px;height:36px;opacity:.95}.lmc-mini-art svg{width:100%;height:100%;display:block}
.lmc-candidate-stack{display:grid;gap:10px}.lmc-contract-card{display:grid;grid-template-columns:minmax(0,1fr) 72px;gap:12px;align-items:center;background:#0b1521;border:1px solid var(--border);border-radius:15px;padding:14px 15px;min-height:118px}.lmc-contract-card.call{border-color:rgba(54,217,111,.55);box-shadow:inset 0 0 0 1px rgba(54,217,111,.12)}.lmc-contract-card.put{border-color:rgba(255,98,91,.55);box-shadow:inset 0 0 0 1px rgba(255,98,91,.12)}.lmc-contract-side{font-size:.70rem;font-weight:950;text-transform:uppercase;letter-spacing:.08em}.lmc-contract-title{font-size:1rem;font-weight:900;margin-top:7px}.lmc-contract-copy{font-size:.74rem;color:var(--muted);line-height:1.45;margin-top:6px}.lmc-contract-badges{display:flex;gap:6px;flex-wrap:wrap;margin-top:9px}.lmc-contract-badge{padding:4px 8px;border-radius:999px;background:var(--panel2);border:1px solid var(--border);font-size:.61rem;color:var(--muted);font-weight:800}.lmc-contract-icon{width:58px;height:58px;border-radius:13px;border:1px solid var(--border);display:flex;align-items:center;justify-content:center;background:#0d1723}
.lmc-active-trade{background:linear-gradient(180deg,var(--panel),#0d1723);border:1px solid var(--border);border-left:5px solid var(--blue);border-radius:var(--radius);padding:17px 18px;margin:3px 0 11px;box-shadow:var(--shadow)}.lmc-active-trade.flat{border-left-color:var(--blue)}.lmc-active-trade.call{border-left-color:var(--green)}.lmc-active-trade.put{border-left-color:var(--red)}.lmc-active-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px}.lmc-active-kicker{font-size:.65rem;text-transform:uppercase;letter-spacing:.10em;color:var(--muted);font-weight:950}.lmc-active-title{font-size:1.42rem;font-weight:960;margin-top:6px;color:var(--text)}.lmc-active-sub{font-size:.75rem;color:var(--muted);margin-top:5px;line-height:1.4}.lmc-active-pnl{text-align:right;min-width:180px}.lmc-active-pnl-label{font-size:.63rem;text-transform:uppercase;color:var(--muted);font-weight:900}.lmc-active-pnl-value{font-size:2.45rem;line-height:1;font-weight:970;margin-top:6px}.lmc-active-pnl-sub{font-size:.72rem;color:var(--muted);margin-top:6px}.lmc-trade-metrics{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:9px;margin-top:14px}.lmc-engine-grid{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:9px}.lmc-engine-focus{margin-top:11px}.lmc-trade-metric{background:#0b1521;border:1px solid #26364b;border-radius:13px;padding:11px 12px;min-height:82px}.lmc-trade-metric-label{font-size:.58rem;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:900}.lmc-trade-metric-value{font-size:1.10rem;font-weight:950;margin-top:7px;color:var(--text)}.lmc-trade-metric-note{font-size:.64rem;color:var(--muted);margin-top:4px;line-height:1.3}.lmc-risk-strip{display:grid;grid-template-columns:1fr 1fr 1fr;gap:9px;margin-top:10px}.lmc-risk-box{border-radius:12px;border:1px solid #26364b;padding:9px 11px;background:#0b1521;font-size:.69rem;color:var(--muted)}.lmc-risk-box strong{color:var(--text);font-size:.80rem}

@media(max-width:1300px){.lmc-active-trade .lmc-trade-metrics{grid-template-columns:repeat(4,1fr)}.lmc-engine-grid{grid-template-columns:repeat(2,1fr)}.lmc-top-strip{grid-template-columns:1fr}.lmc-hero-grid{grid-template-columns:1fr}.lmc-split-grid{grid-template-columns:1fr}.lmc-quick-grid{grid-template-columns:1fr}.fat-metrics{grid-template-columns:repeat(3,1fr)}.fat-checks{grid-template-columns:repeat(2,1fr)}.fat-decision-grid{grid-template-columns:1fr}.fat-paper{grid-template-columns:repeat(4,1fr)}}
@media(max-width:760px){[data-testid="stAppViewBlockContainer"]{padding:.8rem .72rem 1.5rem}.fat-header{align-items:flex-start;flex-direction:column}.fat-badges{justify-content:flex-start}.lmc-logo-title{font-size:1.48rem}.lmc-logo-subtitle{font-size:.70rem}.lmc-active-head{flex-direction:column}.lmc-active-pnl{text-align:left}.lmc-active-trade .lmc-trade-metrics{grid-template-columns:repeat(2,1fr)}.lmc-engine-grid{grid-template-columns:1fr}.lmc-risk-strip{grid-template-columns:1fr}.fat-metrics{grid-template-columns:repeat(2,1fr)}.fat-checks{grid-template-columns:1fr}.fat-paper{grid-template-columns:repeat(2,1fr)}.lmc-contract-card{grid-template-columns:1fr}.lmc-strip-card{grid-template-columns:1fr}.stTabs [data-baseweb="tab"]{padding:0 10px;font-size:.72rem}}

/* v1.8.12.2 hierarchy, spacing and semantic color system */
:root{--orange:#ff9f43;--purple:#b48cff;--success:var(--green);--info:var(--blue);--waiting:var(--gold);--warning:var(--orange);--danger:var(--red);--brain:var(--purple)}
div[data-testid="stVerticalBlock"]{gap:.95rem}.fat-header{padding:3px 0 14px}.fat-badges{gap:7px}.fat-badge{padding:7px 10px}.fat-section-title{font-size:1.20rem;margin:13px 0 10px;letter-spacing:-.015em}.lmc-section-kicker{font-size:.68rem}.lmc-strip-title{font-size:1.30rem}.lmc-active-title{font-size:1.52rem}.lmc-panel,.lmc-active-trade,.lmc-top-strip{margin-bottom:15px}.lmc-top-strip{gap:14px}.lmc-score-big{font-size:2.18rem}.lmc-focus-value{font-size:1.23rem}.lmc-mini-value{font-size:1.19rem}
.fat-dot.blue{background:var(--blue);box-shadow:0 0 10px rgba(89,176,255,.55)}.fat-dot.purple{background:var(--purple);box-shadow:0 0 10px rgba(180,140,255,.55)}.fat-dot.orange{background:var(--orange);box-shadow:0 0 10px rgba(255,159,67,.55)}.fat-orange{color:var(--orange)!important}.fat-purple{color:var(--purple)!important}
.lmc-pill.purple{color:#d8c4ff;border-color:rgba(180,140,255,.38);background:rgba(180,140,255,.12)}.lmc-pill.orange{color:#ffd0a4;border-color:rgba(255,159,67,.38);background:rgba(255,159,67,.12)}
.lmc-trend-summary{border:1px solid #26364b;border-radius:16px;background:#0b1521;padding:16px;min-height:132px}.lmc-trend-label{font-size:.64rem;text-transform:uppercase;color:var(--muted);font-weight:900;letter-spacing:.09em}.lmc-trend-value{font-size:1.62rem;font-weight:960;line-height:1.05;margin-top:8px}.lmc-trend-strength{display:flex;justify-content:space-between;gap:10px;color:var(--muted);font-size:.74rem;margin-top:9px}.lmc-strength-track{height:8px;border-radius:999px;background:#1b2a3d;overflow:hidden;margin-top:8px}.lmc-strength-track span{display:block;height:100%;border-radius:inherit;background:var(--purple)}.lmc-trend-note{font-size:.70rem;color:var(--muted);line-height:1.4;margin-top:9px}
.lmc-reject-label{color:var(--orange);font-weight:900}.lmc-reject-list{margin:7px 0 0;padding-left:18px;color:var(--muted);font-size:.72rem;line-height:1.5}.lmc-contract-pass{color:var(--green);font-weight:850}
.fat-check.info{border-left-color:var(--blue)}
[data-testid="stExpander"] summary p{font-weight:900}.lmc-control-note{font-size:.72rem;color:var(--muted);line-height:1.45}
@media(max-width:760px){.fat-section-title{font-size:1.08rem}.lmc-strip-title{font-size:1.18rem}.lmc-active-title{font-size:1.35rem}.lmc-panel,.lmc-active-trade{margin-bottom:12px}}
</style>
""",
    unsafe_allow_html=True,
)


def _escape(value: object) -> str:
    return html.escape(str(value))


def _format_et(value: datetime | None) -> str:
    return human_datetime(value, include_seconds=True)


def _age_seconds(now: datetime, value: datetime | None) -> str:
    if value is None:
        return "timestamp unavailable"
    seconds = max(0, int((now.astimezone(timezone.utc) - value.astimezone(timezone.utc)).total_seconds()))
    return format_age_seconds(seconds)


def _money(value: float | None) -> str:
    return format_money(value, signed=True)


def _price(value: float | None) -> str:
    return format_money(value)


def _percent(value: float | None, *, signed: bool = False, digits: int = 2) -> str:
    return format_percent(value, signed=signed, digits=digits)


def _trade_choice_label(item: dict[str, object]) -> str:
    pnl = item.get("realized_pnl")
    pnl_text = "OPEN" if pnl is None and str(item.get("status")) == "OPEN" else _money(None if pnl is None else float(pnl))
    opened = human_datetime(item.get("opened_at"), include_seconds=False)
    return f"Trade #{item.get('id')} · {item.get('side')} · {item.get('option_symbol')} · {opened} · {pnl_text}"


def _metric_card(label: str, value: str, sub: str = "", tone: str = "") -> str:
    tone_class = f" fat-{tone}" if tone else ""
    return f'<div class="fat-card"><div class="fat-card-label">{_escape(label)}</div><div class="fat-card-value{tone_class}">{_escape(value)}</div><div class="fat-card-sub">{_escape(sub)}</div></div>'


def _render_metric_grid(cards: Iterable[str]) -> None:
    st.markdown('<div class="fat-grid fat-metrics">' + "".join(cards) + "</div>", unsafe_allow_html=True)




def _tone_color(value: str) -> str:
    value_upper = (value or '').upper()
    if any(token in value_upper for token in {'PASS', 'READY', 'BULL', 'POSITIVE', 'OPEN', 'ACTIVE', 'SETUP'}):
        return 'green'
    if any(token in value_upper for token in {'BLOCK', 'LOCKED', 'BEAR', 'NEGATIVE', 'KILL', 'FAIL'}):
        return 'red'
    return 'gold'


def _svg_icon(name: str, tone: str = 'blue', size: int = 30) -> str:
    palette = {
        'green': '#36d96f', 'red': '#ff5f58', 'gold': '#e4b74c', 'blue': '#59b0ff', 'cyan': '#5ee7ff', 'purple': '#b48cff'
    }
    color = palette.get(tone, palette['blue'])
    base = f'width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"'
    icons = {
        'database': f'<svg {base}><ellipse cx="12" cy="5" rx="6.5" ry="2.7" stroke="{color}" stroke-width="1.7"/><path d="M5.5 5v6c0 1.5 2.9 2.7 6.5 2.7s6.5-1.2 6.5-2.7V5" stroke="{color}" stroke-width="1.7"/><path d="M5.5 11v6c0 1.5 2.9 2.7 6.5 2.7s6.5-1.2 6.5-2.7v-6" stroke="{color}" stroke-width="1.7"/></svg>',
        'pause': f'<svg {base}><circle cx="12" cy="12" r="9" stroke="{color}" stroke-width="1.7"/><path d="M9.5 8v8M14.5 8v8" stroke="{color}" stroke-width="2.1" stroke-linecap="round"/></svg>',
        'engine': f'<svg {base}><path d="M5 16l4-4 3 3 6-7" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/><path d="M18 8h-3V5" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        'gauge': f'<svg {base}><circle cx="12" cy="12" r="8" stroke="{color}" stroke-width="1.7"/><path d="M12 12l4-4" stroke="{color}" stroke-width="1.9" stroke-linecap="round"/><circle cx="12" cy="12" r="1.5" fill="{color}"/></svg>',
        'target': f'<svg {base}><circle cx="12" cy="12" r="8" stroke="{color}" stroke-width="1.7"/><circle cx="12" cy="12" r="4" stroke="{color}" stroke-width="1.7"/><path d="M12 4v3M12 17v3M4 12h3M17 12h3" stroke="{color}" stroke-width="1.7" stroke-linecap="round"/></svg>',
        'hourglass': f'<svg {base}><path d="M8 4h8M8 20h8M8 4c0 4 4 4 4 8s-4 4-4 8M16 4c0 4-4 4-4 8s4 4 4 8" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        'document': f'<svg {base}><path d="M8 3.5h6l3 3V20a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 7 20V5a1.5 1.5 0 0 1 1-1.5Z" stroke="{color}" stroke-width="1.7"/><path d="M14 3.7V7h3.2" stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/><path d="M9.5 11.2h5M9.5 14.2h5M9.5 17.2h3.8" stroke="{color}" stroke-width="1.6" stroke-linecap="round"/></svg>',
    }
    return icons.get(name, icons['gauge'])


def _sparkline_svg(kind: str = 'rise', tone: str = 'green', width: int = 230, height: int = 96) -> str:
    palette = {
        'green': '#36d96f', 'red': '#ff5f58', 'gold': '#e4b74c', 'blue': '#59b0ff', 'purple': '#b48cff'
    }
    color = palette.get(tone, palette['green'])
    if kind == 'fall':
        points = ['6,18','26,24','48,38','70,36','92,49','114,54','136,61','158,66','180,74','205,83']
    elif kind == 'pulse':
        points = ['6,70','24,66','42,68','60,61','78,62','96,51','114,55','132,42','150,48','168,34','186,39','205,20']
    elif kind == 'flat':
        points = ['6,62','36,61','66,62','96,61','126,62','156,61','186,62','205,61']
    else:
        points = ['6,79','24,75','42,77','60,66','78,58','96,62','114,43','132,48','150,34','168,29','186,33','205,21']
    if kind == 'bars':
        rects = [12,18,25,21,32,40,28,46]
        x = 8
        bars = []
        for h in rects:
            bars.append(f'<rect x="{x}" y="{height-h-8}" width="12" height="{h}" rx="2" fill="{color}" opacity="0.75"/>')
            x += 18
        return f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg">' + ''.join(bars) + '</svg>'
    path = ' '.join([('M ' if i == 0 else 'L ') + pt for i, pt in enumerate(points)])
    last_x, last_y = points[-1].split(',')
    first_x, _ = points[0].split(',')
    area = path + f' L {last_x},88 L {first_x},88 Z'
    return f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" fill="none" xmlns="http://www.w3.org/2000/svg"><defs><linearGradient id="g1" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="{color}" stop-opacity="0.30"/><stop offset="100%" stop-color="{color}" stop-opacity="0"/></linearGradient></defs><path d="{path}" stroke="{color}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/><path d="{area}" fill="url(#g1)"/><circle cx="{last_x}" cy="{last_y}" r="4" fill="{color}"/></svg>'


def _micro_art(kind: str, tone: str) -> str:
    return f'<div class="lmc-mini-art">{_sparkline_svg(kind=kind, tone=tone, width=62, height=36)}</div>'


def _lmc_logo_wordmark(
    version_text: str,
    connection,
    *,
    realtime_status: str,
    paper_enabled: bool,
    kill_active_now: bool,
) -> str:
    status_upper = str(realtime_status or "OFFLINE").upper()
    realtime_tone = "green" if status_upper in {"LIVE", "MOCK"} else "red" if status_upper in {"ERROR", "STALE", "STOPPED"} else "gold"
    paper_tone = "green" if paper_enabled else "gold"
    kill_tone_now = "red" if kill_active_now else "green"
    kill_text_now = "KILL ACTIVE" if kill_active_now else "KILL READY"
    provider_text = connection.provider_label.replace("DATA: ", "")
    return f'''<div class="fat-header"><div class="lmc-logo"><div class="lmc-logo-mark"><svg width="26" height="26" viewBox="0 0 26 26" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><rect x="3" y="3" width="20" height="20" rx="4" fill="#0f1723" stroke="#30363d"/><path d="M7 18V9" stroke="#f85149" stroke-width="2.2" stroke-linecap="round"/><rect x="5.8" y="11" width="2.4" height="5.2" rx="1.2" fill="#f85149"/><path d="M13 20V6" stroke="#e6edf3" stroke-width="2.2" stroke-linecap="round"/><rect x="11.8" y="8" width="2.4" height="8.4" rx="1.2" fill="#e6edf3"/><path d="M19 18V5" stroke="#3fb950" stroke-width="2.2" stroke-linecap="round"/><rect x="17.8" y="7.5" width="2.4" height="7.6" rx="1.2" fill="#3fb950"/></svg></div><div><div class="lmc-logo-title">Latino Market Club · Agent Trader</div><div class="lmc-logo-subtitle">{_escape(version_text)} · live execution locked</div></div></div><div class="fat-badges"><div class="fat-badge"><span class="fat-dot {realtime_tone}"></span>{_escape(status_upper)}</div><div class="fat-badge"><span class="fat-dot {paper_tone}"></span>{'PAPER ON' if paper_enabled else 'PAPER OFF'}</div><div class="fat-badge" title="{_escape(connection.detail)}"><span class="fat-dot {connection.provider_tone}"></span>{_escape(provider_text)}</div><div class="fat-badge"><span class="fat-dot {kill_tone_now}"></span>{kill_text_now}</div></div></div>'''


def _paper_status_summary(trade: PaperTrade | None, result: PaperEngineResult | None) -> tuple[str, str, str]:
    if trade is not None:
        pnl = trade.unrealized_pnl
        tone = 'green' if pnl >= 0 else 'red'
        return (f'OPEN {trade.side}', f'{format_integer(trade.quantity)} contracts · {_money(pnl)} · stop {_price(trade.current_stop_option_price)}', tone)
    if result is not None and result.action == 'ENTERED':
        return ('ENTERED', result.message or 'Simulated entry created.', 'green')
    if result is not None and result.blockers:
        return ('FLAT', ' · '.join(result.blockers[:2]), 'gold')
    return ('FLAT', 'No open paper trade.', 'gold')


def _load_market_brain_state() -> dict[str, object]:
    raw = database.get_state("market_structure_brain", "{}")
    try:
        value = json.loads(raw)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _persist_market_brain_state(decision: AgentDecision) -> None:
    if decision.market_brain_state:
        database.set_state("market_structure_brain", json.dumps(decision.market_brain_state, default=str))


def _entry_brain_state(snapshot: LiveMarketSnapshot, decision: AgentDecision):
    regime = classify_market_regime(snapshot, strategy_config, now=snapshot.collected_at)
    history = []
    for row in database.recent_market_snapshot_payloads(20):
        try:
            row_time = datetime.fromisoformat(str(row.get('collected_at')))
            if row_time.tzinfo is None:
                row_time = row_time.replace(tzinfo=timezone.utc)
            if row_time.astimezone(timezone.utc) < snapshot.collected_at.astimezone(timezone.utc):
                history.append(row)
        except Exception:
            continue
    setups = evaluate_entry_setups(
        snapshot, decision, regime, history,
        strategy_config=strategy_config, simulation_config=simulation_config,
    )
    active = [item for item in setups if item.state in {'TRIGGERED', 'ARMED'}]
    best = max(active or list(setups), key=lambda item: item.score)
    return regime, setups, best


def _status_strip(snapshot: LiveMarketSnapshot, decision: AgentDecision, result: PaperEngineResult | None) -> None:
    gate_title = 'DATA READY' if snapshot.ready_for_analysis else ('PREMARKET PAUSED' if snapshot.market_session == 'PREMARKET' else 'DATA BLOCKED')
    gate_detail = 'Quotes, candles, option chain and session calendar are aligned.' if snapshot.ready_for_analysis else ('Regular-session data is not current yet. The simulator will not enter.' if snapshot.market_session == 'PREMARKET' else 'Critical validation checks failed. Review the Data Gate tab.')
    gate_tone = 'green' if snapshot.ready_for_analysis else 'red' if snapshot.market_session != 'PREMARKET' else 'gold'

    if decision.hard_failures:
        agent_detail = 'Hard block: ' + decision.hard_failures[0]
    elif decision.blockers:
        agent_detail = decision.blockers[0]
    elif decision.trend_waiting_for:
        agent_detail = decision.trend_waiting_for
    elif decision.reasons:
        agent_detail = decision.reasons[-1]
    else:
        agent_detail = 'No complete setup yet.'
    bias_upper = (decision.bias or '').upper()
    if 'BEAR' in bias_upper:
        agent_tone = 'red'
    elif 'BULL' in bias_upper:
        agent_tone = 'green'
    else:
        agent_tone = 'green' if decision.action in {'CALL SETUP', 'PUT SETUP'} else 'red' if decision.grade == 'HOLD' and decision.hard_failures else 'gold'

    html = f'''<div class="lmc-top-strip">
    <div class="lmc-strip-card"><div class="lmc-strip-icon">{_svg_icon('database', 'purple')}</div><div><div class="lmc-strip-eyebrow"><span>Data gate</span><span class="lmc-pill {gate_tone}">{_escape(snapshot.market_session)}</span></div><div class="lmc-strip-title">{_escape(gate_title)}</div><div class="lmc-strip-detail">{_escape(gate_detail)}</div><div class="lmc-strip-detail">Collected {_escape(_format_et(snapshot.collected_at))}</div></div></div>
    <div class="lmc-strip-card"><div class="lmc-strip-icon">{_svg_icon('pause' if decision.grade == 'PAUSED' else 'target', 'purple')}</div><div><div class="lmc-strip-eyebrow"><span>Agent state</span><span class="lmc-pill {agent_tone}">{_escape(decision.bias)}</span></div><div class="lmc-strip-title">{_escape(decision.grade)} · {_escape(decision.action)}</div><div class="lmc-strip-detail">{_escape(agent_detail)}</div><div class="lmc-strip-detail">Weighted score {format_score(decision.confidence, digits=0)} · Regime {_escape(decision.regime_name)}</div></div></div></div>'''
    st.markdown(html, unsafe_allow_html=True)


def _render_active_trade_card(snapshot: LiveMarketSnapshot) -> None:
    trade = database.get_open_paper_trade()
    session_realized = database.paper_pnl_for_date(
        as_eastern(snapshot.collected_at).date().isoformat()
    )

    if trade is None:
        side_class = "flat"
        side_tone = "blue"
        pnl_tone = "gold"
        stop_tone = "gold"
        option_name = "No active paper trade"
        title_line = "FLAT · WAITING"
        sub_line = "The position-and-risk panel stays visible at all times. Trade-specific fields show N/A until a position opens."
        pnl_value = "N/A"
        pnl_sub = f"Day realized {_money(session_realized)} · waiting for next valid setup"
        contracts_value, contracts_note = "N/A", "Paper position size"
        bought_value, bought_note = "N/A", "Simulated ask fill"
        current_value, current_note = "N/A", "Executable paper exit"
        stop_value, stop_note = "N/A", "Initial stop N/A"
        stop_gap_value, stop_gap_note = "N/A", "Distance activates after entry"
        qqq_now_value, qqq_now_note = _price(snapshot.qqq_quote.price), "Live QQQ price · entry N/A"
        time_value, time_note = "N/A", "Status FLAT / WAITING"
        mfe, mae = None, None
        combined_session = session_realized
    else:
        current = trade.current_option_price
        pnl = trade.unrealized_pnl
        capital = max(0.01, trade.entry_option_price * 100.0 * trade.quantity + trade.entry_fee)
        pnl_percent = 100.0 * pnl / capital
        held_minutes = max(0, int((datetime.now(timezone.utc) - trade.opened_at.astimezone(timezone.utc)).total_seconds() / 60))
        stop_gap = current - trade.current_stop_option_price
        stop_gap_dollars = stop_gap * 100.0 * trade.quantity
        stop_gap_percent = 100.0 * stop_gap / current if current > 0 else 0.0
        combined_session = session_realized + pnl
        mfe = (trade.highest_option_bid - trade.entry_option_price) * 100.0 * trade.quantity
        mae = (trade.lowest_option_bid - trade.entry_option_price) * 100.0 * trade.quantity
        side_class = "call" if trade.side == "CALL" else "put"
        side_tone = "green" if trade.side == "CALL" else "red"
        pnl_tone = "green" if pnl >= 0 else "red"
        stop_tone = "green" if trade.current_stop_option_price >= trade.entry_option_price else "gold" if stop_gap > 0 else "red"
        protected = trade.current_stop_option_price >= trade.entry_option_price
        stop_label = "PROFIT LOCKED" if protected else "NEXT STOP"
        option_name = f"QQQ {_price(trade.strike)} {trade.side.title()} · {trade.days_to_expiration}DTE"
        title_line = f"<span class=\"fat-{side_tone}\">{trade.side}</span> · {_escape(option_name)}"
        sub_line = f"{_escape(trade.option_symbol)} · opened {_escape(_format_et(trade.opened_at))} · setup {_escape(trade.setup_name)} · defense {_escape(trade.defense_level)} {format_score(trade.defense_score, digits=0)}"
        pnl_value = _money(pnl)
        pnl_sub = f"{_percent(pnl_percent, signed=True)} · session combined {_money(combined_session)}"
        contracts_value, contracts_note = str(trade.quantity), "Paper position size"
        bought_value, bought_note = _price(trade.entry_option_price), "Simulated ask fill"
        current_value, current_note = _price(current), "Executable paper exit"
        stop_value, stop_note = _price(trade.current_stop_option_price), f"Initial {_price(trade.initial_stop_option_price)}"
        stop_gap_value, stop_gap_note = _money(stop_gap_dollars), f"{_money(stop_gap)} / contract · {_percent(stop_gap_percent, signed=True, digits=1)}"
        qqq_now_value, qqq_now_note = _price(snapshot.qqq_quote.price), f"Entry {_price(trade.entry_underlying_price)}"
        time_value, time_note = f"{held_minutes}m", "Status OPEN / MANAGING"

    html = f"""
<div class="lmc-active-trade {side_class}">
  <div class="lmc-active-head">
    <div>
      <div class="lmc-active-kicker">Active position &amp; risk</div>
      <div class="lmc-active-title">{title_line}</div>
      <div class="lmc-active-sub">{sub_line}</div>
    </div>
    <div class="lmc-active-pnl">
      <div class="lmc-active-pnl-label">Trade P&amp;L</div>
      <div class="lmc-active-pnl-value fat-{pnl_tone}">{pnl_value}</div>
      <div class="lmc-active-pnl-sub">{pnl_sub}</div>
    </div>
  </div>
  <div class="lmc-trade-metrics">
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Contracts</div><div class="lmc-trade-metric-value">{contracts_value}</div><div class="lmc-trade-metric-note">{contracts_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Bought at</div><div class="lmc-trade-metric-value">{bought_value}</div><div class="lmc-trade-metric-note">{bought_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Current bid</div><div class="lmc-trade-metric-value fat-{pnl_tone}">{current_value}</div><div class="lmc-trade-metric-note">{current_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Next stop</div><div class="lmc-trade-metric-value fat-{stop_tone}">{stop_value}</div><div class="lmc-trade-metric-note">{stop_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Stop distance</div><div class="lmc-trade-metric-value">{stop_gap_value}</div><div class="lmc-trade-metric-note">{stop_gap_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">QQQ now</div><div class="lmc-trade-metric-value">{qqq_now_value}</div><div class="lmc-trade-metric-note">{qqq_now_note}</div></div>
    <div class="lmc-trade-metric"><div class="lmc-trade-metric-label">Time in trade</div><div class="lmc-trade-metric-value">{time_value}</div><div class="lmc-trade-metric-note">{time_note}</div></div>
  </div>
  <div class="lmc-risk-strip">
    <div class="lmc-risk-box"><strong>{'MFE N/A' if mfe is None else f'MFE {_money(mfe)}'}</strong><br>Best option-bid runup</div>
    <div class="lmc-risk-box"><strong>{'MAE N/A' if mae is None else f'MAE {_money(mae)}'}</strong><br>Worst option-bid drawdown</div>
    <div class="lmc-risk-box"><strong>Day realized {_money(session_realized)}</strong><br>Open + realized {_money(combined_session)}</div>
  </div>
</div>
"""
    st.markdown(html, unsafe_allow_html=True)


def _render_dashboard_overview(snapshot: LiveMarketSnapshot, decision: AgentDecision, result: PaperEngineResult | None) -> None:
    regime, setups, best = _entry_brain_state(snapshot, decision)
    trend_up = snapshot.qqq_1m.ema9 > snapshot.qqq_1m.ema20
    vwap_gap = 100 * (snapshot.qqq_quote.price / snapshot.qqq_1m.vwap - 1)
    total = len(snapshot.market_health_snapshots)
    market_health_tone = 'green' if snapshot.bullish_market_count >= 3 else 'red' if snapshot.bearish_market_count >= 3 else 'gold'
    gex_text = 'UNAVAILABLE' if snapshot.gex is None else snapshot.gex.regime
    gex_note = 'No proxy data' if snapshot.gex is None else f"Net {_gex_money(snapshot.gex.net_gex)} · C {_price(snapshot.gex.call_wall)} · P {_price(snapshot.gex.put_wall)}"
    gex_tone = 'gold' if snapshot.gex is None or snapshot.gex.regime == 'NEUTRAL' else 'green' if snapshot.gex.regime == 'POSITIVE' else 'red'
    readiness_tone = _tone_color(decision.grade)
    vix_value = '—' if snapshot.vix_quote is None else format_number(snapshot.vix_quote.price, digits=2)
    vix_note = 'Change unavailable' if snapshot.vix_quote is None or snapshot.vix_quote.net_change_percent is None else f'{_percent(snapshot.vix_quote.net_change_percent, signed=True)} today'
    trend_label = (decision.market_phase or ('BULLISH' if trend_up else 'BEARISH')).replace('_', ' ')
    trend_tone = _tone_color(trend_label)
    trend_strength = max(0.0, min(100.0, float(decision.trend_confidence or 0.0)))
    trend_note = f"1m EMA9 {_price(snapshot.qqq_1m.ema9)} · EMA20 {_price(snapshot.qqq_1m.ema20)} · 15m/5m structure owns direction"
    call_rejections = _candidate_rejection_reasons(snapshot, 'CALL')
    put_rejections = _candidate_rejection_reasons(snapshot, 'PUT')

    left, right = st.columns([1.6, 1], vertical_alignment='top')
    with left:
        qqq_price_text = _price(snapshot.qqq_quote.price)
        qqq_vwap_text = _price(snapshot.qqq_1m.vwap)
        vwap_gap_text = _percent(vwap_gap, signed=True)
        trend_strength_text = _percent(trend_strength, digits=0)
        best_score_text = format_score(best.score, digits=0)
        invalidation_text = "N/A" if decision.trend_invalidation_level is None else _price(decision.trend_invalidation_level)
        st.markdown(
            f'''<div class="lmc-panel"><div class="lmc-section-kicker">QQQ live overview</div><div class="lmc-hero-grid"><div><div class="lmc-hero-price">{qqq_price_text}</div><div class="lmc-hero-caption">{_escape(_format_et(snapshot.qqq_quote.timestamp))} · {_escape(_age_seconds(snapshot.collected_at, snapshot.qqq_quote.timestamp))} · 1m VWAP {qqq_vwap_text} ({vwap_gap_text})</div></div><div class="lmc-trend-summary"><div class="lmc-trend-label">Current trend</div><div class="lmc-trend-value fat-{trend_tone}">{_escape(trend_label)}</div><div class="lmc-trend-strength"><span>Structure strength</span><strong>{trend_strength_text}</strong></div><div class="lmc-strength-track"><span style="width:{trend_strength:.0f}%"></span></div><div class="lmc-trend-note">{_escape(trend_note)}</div></div></div><div class="lmc-split-grid"><div class="lmc-focus-card"><div class="lmc-focus-label">Market structure</div><div class="lmc-focus-value fat-{trend_tone}">{_escape(trend_label)}</div><div class="lmc-focus-note">Invalidation {_escape(invalidation_text)}</div><div class="lmc-focus-icon">{_svg_icon('gauge','blue',28)}</div></div><div class="lmc-focus-card"><div class="lmc-focus-label">Best current setup</div><div class="lmc-focus-value">{_escape(best.display_name)}</div><div class="lmc-focus-note">{_escape(best.state)} · {best_score_text}</div><div class="lmc-focus-icon">{_svg_icon('target','purple',28)}</div></div><div class="lmc-focus-card"><div class="lmc-focus-label">Waiting for</div><div class="lmc-focus-value">{_escape(best.waiting_for or best.trigger_detail or 'No valid trigger')}</div><div class="lmc-focus-note">Side {_escape(best.side)} · {_escape(best.reason)}</div><div class="lmc-focus-icon">{_svg_icon('hourglass','cyan',28)}</div></div></div></div>''',
            unsafe_allow_html=True,
        )
        with st.expander('See what the entry brain is watching', expanded=False):
            st.caption('The 15m/5m structure owns the durable trend. The 2m/1m charts classify pullback versus resumption. Weighted scores and pattern labels provide context but cannot flip an intact trend.')
            rows = [{'Setup': item.display_name, 'Side': item.side, 'Status': item.state, 'Score': item.score, 'Why': item.reason, 'Next requirement': item.waiting_for or item.trigger_detail} for item in setups]
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            st.caption('Regime evidence: ' + ' · '.join(regime.reasons))
        st.markdown('<div class="fat-section-title">Market cockpit</div>', unsafe_allow_html=True)
        st.dataframe(pd.DataFrame(_indicator_rows(snapshot)), hide_index=True, width="stretch", height=242)
        st.caption(f"Option chain: {format_integer(snapshot.option_contract_count)} contracts · {option_config.get('profile_name')} · live execution locked")
    with right:
        st.markdown(f'''<div class="lmc-panel lmc-panel-tight"><div class="lmc-card-head"><div><div class="lmc-section-kicker">Trade readiness</div><div class="lmc-score-big">{format_score(decision.confidence, digits=0)}</div></div><div class="lmc-pill {readiness_tone}">{_escape(decision.grade)}</div></div><div class="lmc-list">Action: <strong>{_escape(decision.action)}</strong><br>Selected contract: {_escape(decision.selected_contract or 'None')}<br>Call {format_score(decision.call_alignment)} · Put {format_score(decision.put_alignment)}</div><div class="lmc-divider"></div><div class="lmc-quick-grid"><div class="lmc-mini-panel"><div class="lmc-mini-label">1m EMA trend</div><div class="lmc-mini-value fat-{'green' if trend_up else 'red'}">{'BULLISH' if trend_up else 'BEARISH'}</div><div class="lmc-mini-note">EMA9 {_price(snapshot.qqq_1m.ema9)} · EMA20 {_price(snapshot.qqq_1m.ema20)}</div>{_micro_art('fall' if not trend_up else 'flat','red' if not trend_up else 'blue')}</div><div class="lmc-mini-panel"><div class="lmc-mini-label">Market health</div><div class="lmc-mini-value fat-{market_health_tone}">{snapshot.bullish_market_count}/{total} BULL</div><div class="lmc-mini-note">QQQ · SPY · DIA · IWM</div>{_micro_art('rise','green')}</div><div class="lmc-mini-panel"><div class="lmc-mini-label">VIX</div><div class="lmc-mini-value fat-gold">{vix_value}</div><div class="lmc-mini-note">{vix_note}</div>{_micro_art('pulse','purple')}</div><div class="lmc-mini-panel"><div class="lmc-mini-label">GEX regime</div><div class="lmc-mini-value fat-{gex_tone}">{_escape(gex_text)}</div><div class="lmc-mini-note">{_escape(gex_note)}</div>{_micro_art('bars','green' if gex_tone == 'green' else 'red' if gex_tone == 'red' else 'gold')}</div></div></div>''', unsafe_allow_html=True)
        st.markdown('<div class="fat-section-title">Tradable contracts</div>', unsafe_allow_html=True)
        st.markdown('<div class="lmc-candidate-stack">' + _candidate_card(snapshot.call_candidate, 'Call', call_rejections) + _candidate_card(snapshot.put_candidate, 'Put', put_rejections) + '</div>', unsafe_allow_html=True)
        if snapshot.qqq_5m_structure is not None:
            structure = snapshot.qqq_5m_structure
            atr_buffer = snapshot.qqq_5m.atr14 * float(simulation_config.get('structure_buffer_atr_multiple', 0.10))
            hl = 'pending' if structure.latest_higher_low is None else f"HL {_price(structure.latest_higher_low)} → call exit {_price(structure.latest_higher_low - atr_buffer)}"
            lh = 'pending' if structure.latest_lower_high is None else f"LH {_price(structure.latest_lower_high)} → put exit {_price(structure.latest_lower_high + atr_buffer)}"
            completed = '—' if structure.latest_completed_close is None else _price(structure.latest_completed_close)
            st.caption(f"Confirmed 5m structure: {hl} · {lh} · completed close {completed} · 0.10 ATR buffer")


def _candidate_rejection_reasons(snapshot: LiveMarketSnapshot, side: str) -> tuple[str, ...]:
    candidate = snapshot.call_candidate if side.upper() == 'CALL' else snapshot.put_candidate
    if candidate is not None:
        return ()
    try:
        return diagnose_option_selection(
            data_engine.last_option_chain or {},
            side,
            option_config,
            now=snapshot.collected_at,
            underlying_price=snapshot.qqq_quote.price,
        )
    except Exception:
        return ("No contract passed the configured profile",)


def _data_banner(snapshot: LiveMarketSnapshot) -> None:
    failed = [check for check in snapshot.checks if check.critical and not check.passed]
    if snapshot.ready_for_analysis:
        css, title, detail = "pass", "DATA GATE PASSED", "Quotes, candles, option chain and exchange calendar are aligned."
    elif snapshot.market_session == "PREMARKET":
        css, title, detail = "wait", "PREMARKET — ANALYSIS PAUSED", "Regular-session data is not current yet. The simulator will not enter."
    else:
        css, title, detail = "block", "DATA GATE BLOCKED", f"{len(failed)} critical validation check{'s' if len(failed) != 1 else ''} failed."
    st.markdown(f'<div class="fat-banner {css}"><div><div class="fat-banner-title">{title}</div><div class="fat-banner-detail">{_escape(detail)}</div></div><div class="fat-banner-side">{snapshot.market_session}<br>{_format_et(snapshot.collected_at)}</div></div>', unsafe_allow_html=True)


def _decision_banner(decision: AgentDecision) -> None:
    css = "pass" if decision.action in {"CALL SETUP", "PUT SETUP"} else "block" if decision.grade == "HOLD" and decision.hard_failures else "wait"
    if decision.hard_failures:
        detail = "Hard block: " + decision.hard_failures[0]
    elif decision.blockers:
        detail = decision.blockers[0]
    elif decision.reasons:
        detail = decision.reasons[-1]
    else:
        detail = "No complete setup yet."
    st.markdown(f'<div class="fat-banner {css}"><div><div class="fat-banner-title">AGENT: {_escape(decision.grade)} · {_escape(decision.action)}</div><div class="fat-banner-detail">{_escape(detail)}</div></div><div class="fat-banner-side">{_escape(decision.bias)}<br>{format_score(decision.confidence, digits=0)} weighted score</div></div>', unsafe_allow_html=True)


def _candidate_card(
    candidate: OptionCandidate | None,
    side: str,
    rejection_reasons: tuple[str, ...] = (),
) -> str:
    css = 'call' if side.lower() == 'call' else 'put'
    tone = 'green' if side.lower() == 'call' else 'red'
    icon = _svg_icon('document', tone, 32)
    if candidate is None:
        reasons = rejection_reasons or ('No contract passed the configured profile',)
        reason_html = ''.join(f'<li>{_escape(reason)}</li>' for reason in reasons[:4])
        copy = f'<span class="lmc-reject-label">Rejected because:</span><ul class="lmc-reject-list">{reason_html}</ul>'
        return f'<div class="lmc-contract-card {css}"><div><div class="lmc-contract-side">{side.upper()}</div><div class="lmc-contract-title">No valid contract</div><div class="lmc-contract-copy">{copy}</div></div><div class="lmc-contract-icon">{icon}</div></div>'
    selection_label = candidate.reasons[0] if candidate.reasons else 'validated ITM contract'
    bid_text = '—' if candidate.bid is None else _price(candidate.bid)
    ask_text = '—' if candidate.ask is None else _price(candidate.ask)
    badges = [
        f'Delta {format_number(candidate.delta, digits=2, grouping=False)}' if candidate.delta is not None else 'Delta —',
        f'Spread {_price(candidate.spread)}' if candidate.spread is not None else 'Spread —',
        f'Vol {format_integer(candidate.volume)}',
        f'OI {format_integer(candidate.open_interest)}',
    ]
    badge_html = ''.join(f'<span class="lmc-contract-badge">{_escape(item)}</span>' for item in badges)
    title = _escape(candidate.friendly_name)
    copy = f'<span class="lmc-contract-pass">{_escape(selection_label)}</span> · strike {_price(candidate.strike)} · bid {bid_text} · ask {ask_text}'
    return f'<div class="lmc-contract-card {css}"><div><div class="lmc-contract-side">{side.upper()}</div><div class="lmc-contract-title">{title}</div><div class="lmc-contract-copy">{copy}</div><div class="lmc-contract-badges">{badge_html}</div></div><div class="lmc-contract-icon">{icon}</div></div>'


def _indicator_rows(snapshot: LiveMarketSnapshot) -> list[dict[str, object]]:
    rows = []
    for item in [snapshot.qqq_1m, snapshot.qqq_2m, snapshot.qqq_5m, snapshot.qqq_15m, snapshot.spy_5m, snapshot.dia_5m, snapshot.iwm_5m]:
        if item is None:
            continue
        state = "BULL" if item.bullish else "BEAR" if item.bearish else "MIXED"
        rows.append({
            "Market": item.symbol, "TF": f"{item.interval_minutes}m", "Price": round(item.close, 2),
            "VWAP": round(item.vwap, 2), "EMA9": round(item.ema9, 2), "EMA20": round(item.ema20, 2),
            "EMA9 slope": None if item.ema9_slope is None else round(item.ema9_slope, 3),
            "RSI14": None if item.rsi14 is None else round(item.rsi14, 1),
            "ATR": round(item.atr14, 3), "ADX": None if item.adx14 is None else round(item.adx14, 1),
            "RVOL": None if item.relative_volume is None else round(item.relative_volume, 2),
            "ATR x": None if item.atr_expansion is None else round(item.atr_expansion, 2), "State": state,
        })
    return rows


def _session_window_label(snapshot: LiveMarketSnapshot) -> str:
    if snapshot.market_session != "REGULAR":
        return snapshot.market_session.replace("_", " ")
    clock = as_eastern(snapshot.collected_at).time()
    if clock < datetime.strptime("10:30", "%H:%M").time():
        return "OPENING DRIVE"
    if clock < datetime.strptime("12:00", "%H:%M").time():
        return "MORNING TREND"
    if clock < datetime.strptime("14:00", "%H:%M").time():
        return "MIDDAY"
    if clock < datetime.strptime("15:15", "%H:%M").time():
        return "AFTERNOON"
    return "POWER HOUR"


def _focus_side(snapshot: LiveMarketSnapshot, decision: AgentDecision, best: EntrySetupAssessment | None = None) -> str:
    if decision.action == "CALL SETUP":
        return "CALL"
    if decision.action == "PUT SETUP":
        return "PUT"
    if best is not None and best.side in {"CALL", "PUT"}:
        return best.side
    return "CALL" if decision.call_alignment >= decision.put_alignment else "PUT"


def _plan_map(snapshot: LiveMarketSnapshot, decision: AgentDecision, best: EntrySetupAssessment | None = None) -> dict[str, object]:
    price = snapshot.qqq_quote.price
    atr = max(snapshot.qqq_5m.atr14, 0.01)
    side = _focus_side(snapshot, decision, best)
    levels = snapshot.context_v2.levels if snapshot.context_v2 is not None else None
    support = levels.nearest_support if levels is not None else None
    resistance = levels.nearest_resistance if levels is not None else None
    if side == "CALL":
        stop = support.value if support is not None and support.value < price else min(snapshot.qqq_1m.ema20, snapshot.qqq_1m.vwap, price - 0.35 * atr)
        target = resistance.value if resistance is not None and resistance.value > price else price + atr
        risk = max(0.01, price - stop)
        reward = max(0.01, target - price)
        structure_ref = support.name if support is not None else "EMA20 / VWAP"
        target_ref = resistance.name if resistance is not None else "1 ATR expansion"
    else:
        stop = resistance.value if resistance is not None and resistance.value > price else max(snapshot.qqq_1m.ema20, snapshot.qqq_1m.vwap, price + 0.35 * atr)
        target = support.value if support is not None and support.value < price else price - atr
        risk = max(0.01, stop - price)
        reward = max(0.01, price - target)
        structure_ref = resistance.name if resistance is not None else "EMA20 / VWAP"
        target_ref = support.name if support is not None else "1 ATR expansion"
    rr = reward / risk if risk > 0 else 0.0
    room_label = "GOOD ROOM" if rr >= 1.6 else "TRADABLE" if rr >= 1.1 else "TIGHT ROOM"
    room_tone = "green" if rr >= 1.6 else "gold" if rr >= 1.1 else "red"
    return {
        "side": side,
        "entry": price,
        "stop": stop,
        "target": target,
        "risk": risk,
        "reward": reward,
        "rr": rr,
        "room_label": room_label,
        "room_tone": room_tone,
        "structure_ref": structure_ref,
        "target_ref": target_ref,
    }


def _chase_map(snapshot: LiveMarketSnapshot, side: str, plan: dict[str, object]) -> dict[str, object]:
    price = snapshot.qqq_quote.price
    atr = max(snapshot.qqq_1m.atr14, 0.01)
    vwap_ext = abs(price - snapshot.qqq_1m.vwap) / atr
    ema_ext = abs(price - snapshot.qqq_1m.ema9) / atr
    tf_ext = abs(price - snapshot.qqq_5m.ema9) / max(snapshot.qqq_5m.atr14, 0.01)
    rsi = snapshot.qqq_1m.rsi14 if snapshot.qqq_1m.rsi14 is not None else 50.0
    score = 0.0
    score += min(25.0, max(0.0, (vwap_ext - 0.30) * 35.0))
    score += min(20.0, max(0.0, (ema_ext - 0.20) * 35.0))
    score += min(20.0, max(0.0, (tf_ext - 0.35) * 25.0))
    if side == "CALL" and rsi >= 68:
        score += min(20.0, (rsi - 68.0) * 1.6)
    if side == "PUT" and rsi <= 32:
        score += min(20.0, (32.0 - rsi) * 1.6)
    if float(plan.get("rr", 0.0)) < 1.1:
        score += 15.0
    score = max(0.0, min(100.0, score))
    if score >= 76:
        label, tone = "EXHAUSTED", "red"
    elif score >= 56:
        label, tone = "CHASING", "red"
    elif score >= 36:
        label, tone = "LATE", "gold"
    elif score >= 18:
        label, tone = "OPTIMAL", "green"
    else:
        label, tone = "EARLY", "green"
    return {
        "label": label,
        "tone": tone,
        "score": score,
        "vwap_ext": vwap_ext,
        "ema_ext": ema_ext,
        "rsi": rsi,
    }


def _relative_strength_cards(snapshot: LiveMarketSnapshot) -> list[str]:
    items = [snapshot.qqq_5m, snapshot.spy_5m]
    if snapshot.dia_5m is not None:
        items.append(snapshot.dia_5m)
    if snapshot.iwm_5m is not None:
        items.append(snapshot.iwm_5m)
    cards = []
    relative_gaps = {}
    for item in items:
        gap = 100.0 * (item.close / item.vwap - 1.0) if item.vwap else 0.0
        relative_gaps[item.symbol] = gap
    qqq_gap = relative_gaps.get("QQQ", 0.0)
    peers = [value for key, value in relative_gaps.items() if key != "QQQ"]
    leader_delta = qqq_gap - (sum(peers) / len(peers) if peers else 0.0)
    for item in items:
        gap = relative_gaps[item.symbol]
        tone = "green" if item.bullish else "red" if item.bearish else "gold"
        cards.append(_metric_card(item.symbol, _percent(gap, signed=True), f"vs VWAP · RSI {format_number(item.rsi14, digits=0, grouping=False)}" if item.rsi14 is not None else "vs VWAP", tone))
    leader_tone = "green" if leader_delta >= 0.10 else "red" if leader_delta <= -0.10 else "gold"
    cards.append(_metric_card("QQQ relative strength", _percent(leader_delta, signed=True), "vs SPY / DIA / IWM basket", leader_tone))
    return cards


def _integrity_cards(snapshot: LiveMarketSnapshot) -> list[str]:
    cards = []
    feeds = [
        ("QQQ 1m", snapshot.qqq_1m, 75),
        ("QQQ 2m", snapshot.qqq_2m, 150),
        ("QQQ 5m", snapshot.qqq_5m, 330),
        ("QQQ 15m", snapshot.qqq_15m, 960),
        ("SPY 5m", snapshot.spy_5m, 330),
    ]
    if snapshot.dia_5m is not None:
        feeds.append(("DIA 5m", snapshot.dia_5m, 330))
    if snapshot.iwm_5m is not None:
        feeds.append(("IWM 5m", snapshot.iwm_5m, 330))
    for label, item, fresh_seconds in feeds:
        if item is None:
            cards.append(_metric_card(label, "MISSING", "Feed unavailable", "red"))
            continue
        age = _age_seconds(snapshot.collected_at, item.timestamp)
        actual_age = abs((snapshot.collected_at.astimezone(timezone.utc) - item.timestamp.astimezone(timezone.utc)).total_seconds())
        tone = "green" if actual_age <= fresh_seconds else "gold" if actual_age <= fresh_seconds * 2 else "red"
        cards.append(_metric_card(label, "FRESH" if tone == "green" else "STALE" if tone == "red" else "AGING", f"{age} · candles {item.candle_count}", tone))
    return cards


def _decision_path_cards(snapshot: LiveMarketSnapshot, decision: AgentDecision, best: EntrySetupAssessment, plan: dict[str, object], chase: dict[str, object]) -> list[str]:
    data_tone = "green" if snapshot.ready_for_analysis else "red"
    regime_tone = "green" if decision.regime_confidence >= 65 else "gold" if decision.regime_confidence >= 45 else "red"
    setup_tone = "green" if best.state in {"TRIGGERED", "ARMED"} else "gold" if best.state in {"WATCH", "BUILDING"} else "red"
    trigger_tone = "green" if best.state == "TRIGGERED" else "gold" if best.state == "ARMED" else "red"
    room_tone = str(plan.get("room_tone", "gold"))
    chase_tone = str(chase.get("tone", "gold"))
    final_tone = _tone_color(decision.grade)
    return [
        _metric_card("1. Data gate", "PASS" if snapshot.ready_for_analysis else "BLOCK", snapshot.market_session, data_tone),
        _metric_card("2. Regime", decision.regime_name.replace("_", " "), f"{_percent(decision.regime_confidence, digits=0)} confidence", regime_tone),
        _metric_card("3. Opportunity", best.display_name, best.state, setup_tone),
        _metric_card("4. Trigger", best.state, best.waiting_for or best.trigger_detail or best.reason, trigger_tone),
        _metric_card("5. Room / R", format_r_multiple(plan['rr']), f"{plan['room_label']} · {plan['side']}", room_tone),
        _metric_card("6. Timing", str(chase.get("label")), format_score(float(chase.get('score', 0.0)), digits=0), chase_tone),
        _metric_card("7. Execution", decision.grade, decision.action, final_tone),
    ]


def _render_visual_context(snapshot: LiveMarketSnapshot, decision: AgentDecision, best: EntrySetupAssessment) -> None:
    plan = _plan_map(snapshot, decision, best)
    chase = _chase_map(snapshot, str(plan['side']), plan)
    _render_metric_grid([
        _metric_card("Session window", _session_window_label(snapshot), _format_et(snapshot.collected_at), "blue"),
        _metric_card("Primary side", str(plan['side']), f"Call {format_score(decision.call_alignment, digits=0)} · Put {format_score(decision.put_alignment, digits=0)}", "green" if str(plan['side']) == 'CALL' else 'red'),
        _metric_card("Estimated stop", _price(float(plan['stop'])), str(plan['structure_ref'])),
        _metric_card("Estimated target", _price(float(plan['target'])), str(plan['target_ref'])),
        _metric_card("Reward / risk", format_r_multiple(float(plan['rr'])), str(plan['room_label']), str(plan['room_tone'])),
        _metric_card("Chase detector", str(chase['label']), f"VWAP {format_number(float(chase['vwap_ext']), digits=2)} ATR · RSI {format_number(float(chase['rsi']), digits=0, grouping=False)}", str(chase['tone'])),
    ])
    st.caption("Pre-trade map is a planning overlay. It estimates room using nearest support/resistance or a 1 ATR fallback. A qualified directional decision may enter through the primary chart-trend trigger; optional pattern labels provide extra context.")
    st.markdown("#### Visual decision path")
    _render_metric_grid(_decision_path_cards(snapshot, decision, best, plan, chase))
    st.markdown("#### Relative strength and market breadth")
    _render_metric_grid(_relative_strength_cards(snapshot))
    st.markdown("#### Data integrity")
    _render_metric_grid(_integrity_cards(snapshot))


def _render_context_v2_tab(snapshot: LiveMarketSnapshot, decision: AgentDecision) -> None:
    context = snapshot.context_v2
    if context is None:
        st.warning("Multi-timeframe context is unavailable. The agent should not trade until the higher-timeframe feed is restored.")
        return
    best = max(decision.setup_assessments or (), key=lambda item: item.score, default=None)
    if best is None:
        _, setups, best = _entry_brain_state(snapshot, decision)
    _render_visual_context(snapshot, decision, best)
    tone = "green" if context.overall_score >= 15 else "red" if context.overall_score <= -15 else "gold"
    st.markdown("#### Full ten-timeframe map")
    _render_metric_grid([
        _metric_card("Overall market map", context.overall_direction.replace("_", " "), f"Score {format_number(context.overall_score, digits=1, signed=True)}", tone),
        _metric_card("Monthly–4H", format_number(context.higher_timeframe_score, digits=1, signed=True), "Higher-timeframe map", "green" if context.higher_timeframe_score >= 15 else "red" if context.higher_timeframe_score <= -15 else "gold"),
        _metric_card("1H–15m", format_number(context.session_score, digits=1, signed=True), "Session environment", "green" if context.session_score >= 15 else "red" if context.session_score <= -15 else "gold"),
        _metric_card("5m–1m", format_number(context.execution_score, digits=1, signed=True), "Direction / setup / trigger", "green" if context.execution_score >= 15 else "red" if context.execution_score <= -15 else "gold"),
        _metric_card("Alignment", context.alignment_label.replace("_", " "), context.trade_style.replace("_", " ")),
        _metric_card("Compression", ", ".join(context.compression_timeframes) or "None", "Squeeze fired: " + (", ".join(context.squeeze_fired_timeframes) or "None"), "gold" if context.compression_timeframes else "green"),
    ])
    st.caption("Monthly/weekly/daily/4h build the map. 1h/30m/15m classify the session. 5m chooses direction. 2m develops the setup. 1m executes. Higher timeframes modify confidence and management; they do not automatically veto a valid intraday trade.")
    rows = []
    for item in context.timeframes:
        rows.append({
            "Timeframe": item.timeframe,
            "Trend": item.trend.replace("_", " "),
            "Structure": item.structure.replace("_", " "),
            "Score": item.score,
            "EMA stack": item.ema_alignment.replace("_", " "),
            "RSI14": None if item.rsi14 is None else round(item.rsi14, 1),
            "ADX14": None if item.adx14 is None else round(item.adx14, 1),
            "BB width percentile": None if item.bollinger_bandwidth_percentile is None else round(item.bollinger_bandwidth_percentile, 1),
            "Squeeze": item.squeeze_state.replace("_", " "),
            "Momentum": None if item.momentum is None else round(item.momentum, 3),
            "Evidence": " · ".join(item.reasons),
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=390)

    levels = context.levels
    if levels is not None:
        l1, l2 = st.columns(2)
        support = levels.nearest_support
        resistance = levels.nearest_resistance
        l1.info("Nearest support: " + ("Unavailable" if support is None else f"{support.name} {_price(support.value)} · {format_number(support.distance_atr, digits=2)} ATR · {support.timeframe}"))
        l2.info("Nearest resistance: " + ("Unavailable" if resistance is None else f"{resistance.name} {_price(resistance.value)} · {format_number(resistance.distance_atr, digits=2)} ATR · {resistance.timeframe}"))
        level_rows = [{
            "Level": item.name, "Price": round(item.value, 2), "Role": item.role,
            "Category": item.category, "Timeframe": item.timeframe,
            "Distance (ATR)": item.distance_atr,
        } for item in levels.reaction_levels]
        st.dataframe(pd.DataFrame(level_rows), hide_index=True, width="stretch")

    st.markdown("#### Decision components")
    components = pd.DataFrame([
        {"Component": "Higher-timeframe context", "Score": decision.context_score},
        {"Component": "Session context", "Score": decision.session_score},
        {"Component": "Intraday trend", "Score": decision.trend_score},
        {"Component": "Execution quality", "Score": decision.execution_score},
        {"Component": "Location / room", "Score": decision.location_score},
        {"Component": "GEX context", "Score": decision.gex_context_score},
    ])
    st.dataframe(components, hide_index=True, width="stretch")
    st.caption("GEX is intentionally contextual. It can warn about a reaction zone, reduce confidence, change targets or demand a retest, but it cannot independently block a valid price-action trade.")


def _checks_html(snapshot: LiveMarketSnapshot) -> str:
    cards = []
    for check in snapshot.checks:
        css = "pass" if check.passed else "block" if check.critical else "info"
        label = "PASS" if check.passed else "BLOCK" if check.critical else "INFO"
        cards.append(f'<div class="fat-check {css}"><div class="fat-check-name">{label} · {_escape(check.name)}</div><div class="fat-check-detail">{_escape(check.detail)}</div></div>')
    return '<div class="fat-checks">' + "".join(cards) + "</div>"


def _decision_check_frame(checks) -> pd.DataFrame:
    return pd.DataFrame([
        {
            "Status": check.status or ("PASS" if check.passed else "BLOCK" if check.required else "CAUTION"),
            "Type": "HARD" if check.required else "SOFT",
            "Points": f"{format_number(check.points, digits=1)}/{format_number(check.weight, digits=1)}",
            "Category": check.category,
            "Point considered": check.name,
            "Current detail": check.detail,
        }
        for check in checks
    ])


def _hard_rule_summary(checks) -> str:
    hard = [check for check in checks if check.required]
    passed = sum(check.passed for check in hard)
    return f"{passed}/{len(hard)} hard rules"


def _render_decision_tab(decision: AgentDecision, result: PaperEngineResult | None = None) -> None:
    st.markdown(
        f'<div class="fat-decision-grid"><div class="fat-decision-box"><div class="fat-decision-label">Current grade</div><div class="fat-decision-value">{_escape(decision.grade)}</div><div class="fat-list">Action: {_escape(decision.action)}<br>Selected: {_escape(decision.selected_contract or "None")}</div></div><div class="fat-decision-box"><div class="fat-decision-label">Call weighted score</div><div class="fat-decision-value">{format_score(decision.call_alignment)}</div><div class="fat-list">{_escape(_hard_rule_summary(decision.call_checks))}<br>Entry threshold {format_number(strategy_config.get("minimum_entry_score", 72), digits=0, grouping=False)}</div></div><div class="fat-decision-box"><div class="fat-decision-label">Put weighted score</div><div class="fat-decision-value">{format_score(decision.put_alignment)}</div><div class="fat-list">{_escape(_hard_rule_summary(decision.put_checks))}<br>Strong threshold {format_number(strategy_config.get("strong_entry_score", 85), digits=0, grouping=False)}</div></div></div>',
        unsafe_allow_html=True,
    )
    st.caption(f"Market regime: {decision.regime_name} · confidence {_percent(decision.regime_confidence, digits=0)} · trade style {decision.trade_style.replace('_', ' ')}")
    component_cols = st.columns(6)
    component_values = [
        ("HTF", decision.context_score), ("Session", decision.session_score),
        ("Trend", decision.trend_score), ("Execution", decision.execution_score),
        ("Location", decision.location_score), ("GEX context", decision.gex_context_score),
    ]
    for column, (label, value) in zip(component_cols, component_values):
        column.metric(label, format_number(value, digits=0, grouping=False))
    c1, c2 = st.columns(2)
    c1.progress(min(1.0, decision.call_alignment / 100.0))
    c2.progress(min(1.0, decision.put_alignment / 100.0))
    call_tab, put_tab = st.tabs([f"CALL score · {format_score(decision.call_alignment, digits=0)}", f"PUT score · {format_score(decision.put_alignment, digits=0)}"])
    with call_tab:
        if decision.call_checks:
            st.dataframe(_decision_check_frame(decision.call_checks), hide_index=True, width="stretch", height=590)
        else:
            st.info("The agent is paused before the full checklist is evaluated. Review the blocker above.")
    with put_tab:
        if decision.put_checks:
            st.dataframe(_decision_check_frame(decision.put_checks), hide_index=True, width="stretch", height=590)
        else:
            st.info("The agent is paused before the full checklist is evaluated. Review the blocker above.")
    st.caption("Only safety, data and minimum directional-evidence rows are HARD. Context, SPY, market health, structure, VIX, extension, levels and GEX are weighted evidence. After the score qualifies, 1m/2m/5m chart-trend alignment is the primary paper-entry trigger.")
    if result is not None and result.blockers:
        st.error("FINAL EXECUTION GATE: " + " · ".join(result.blockers[:4]))
    elif result is not None and result.action == "ENTERED":
        st.success("FINAL EXECUTION GATE: PASSED — simulated entry created.")


def _paper_bar(trade: PaperTrade | None, result: PaperEngineResult | None) -> None:
    performance = database.paper_performance()
    if trade is None:
        action = "FLAT" if result is None else result.action
        message = "Waiting for a fully qualified setup." if result is None else (" · ".join(result.blockers[:3]) if result.blockers else result.message)
        items = [("Position manager", action), ("Status", message), ("Closed", str(performance.closed_trades)), ("Win rate", _percent(performance.win_rate, digits=1)), ("Total P&L", _money(performance.total_pnl)), ("Expectancy", _money(performance.expectancy)), ("Drawdown", _price(performance.max_drawdown))]
        css = "loss" if performance.total_pnl < 0 else ""
    else:
        pnl = trade.unrealized_pnl
        held = max(0, int((datetime.now(timezone.utc) - trade.opened_at.astimezone(timezone.utc)).total_seconds() / 60))
        structure = "Pending"
        if trade.structure_exit_price is not None:
            label = "HL" if trade.side == "CALL" else "LH"
            structure = f"{label} exit {_price(trade.structure_exit_price)}"
        items = [("Open paper trade", f"{trade.side} · {trade.quantity} contracts"), ("Setup / regime", f"{trade.setup_name} · {trade.regime_name}"), ("Entry", _price(trade.entry_option_price)), ("Current bid", _price(trade.current_option_price)), ("P&L", _money(pnl)), ("Premium stop", _price(trade.current_stop_option_price)), ("Defense / age", f"{trade.defense_level} {format_score(trade.defense_score, digits=0)} · {format_duration(held * 60)}")]
        css = "open" if pnl >= 0 else "loss"
    body = "".join(f'<div class="fat-paper-item"><div class="fat-paper-label">{_escape(label)}</div><div class="fat-paper-value">{_escape(value)}</div></div>' for label, value in items)
    st.markdown(f'<div class="fat-paper {css}">{body}</div>', unsafe_allow_html=True)


def _group_paper_events(events: list[dict[str, object]]) -> list[dict[str, object]]:
    grouped: list[dict[str, object]] = []
    for row in events:
        event_type = str(row.get("event_type") or "EVENT")
        message = str(row.get("message") or "")
        created_at = row.get("created_at")
        try:
            stamp = datetime.fromisoformat(str(created_at))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
        except Exception:
            stamp = None
        previous = grouped[-1] if grouped else None
        close_in_time = False
        if previous is not None and stamp is not None and previous.get("_stamp") is not None:
            close_in_time = abs((previous["_stamp"] - stamp).total_seconds()) <= 120
        if previous is not None and previous["event_type"] == event_type and previous["message"] == message and close_in_time:
            previous["count"] = int(previous["count"]) + 1
            continue
        grouped.append({
            "created_at": created_at,
            "event_type": event_type,
            "message": message,
            "count": 1,
            "_stamp": stamp,
        })
    for row in grouped:
        row.pop("_stamp", None)
        if int(row["count"]) > 1:
            row["message"] = f"{row['message']} · {row['count']} repeats grouped"
    return grouped


def _render_paper_tab(snapshot: LiveMarketSnapshot) -> None:
    trade = database.get_open_paper_trade()
    perf = database.paper_performance()
    trades = database.recent_paper_trades(200)
    events = database.recent_paper_events(200)
    setup_rollup = database.paper_setup_breakdown()
    sessions = database.paper_session_count()
    best_setup = max(setup_rollup, key=lambda row: float(row.get("Expectancy") or 0.0), default=None)
    weakest_setup = min(setup_rollup, key=lambda row: float(row.get("Expectancy") or 0.0), default=None)
    readiness_tone = "green" if perf.closed_trades >= 100 and sessions >= 20 else "gold" if perf.closed_trades >= 25 or sessions >= 5 else "red"

    review_center_tab, performance_tab, statistics_tab, review_tab, journal_tab = st.tabs([
        "Review Center", "Performance", "Statistics", "Trade review", "Journal"
    ])

    with review_center_tab:
        _render_review_center()

    with performance_tab:
        _render_metric_grid([
            _metric_card("Closed trades", str(perf.closed_trades), f"{perf.wins} wins · {perf.losses} losses"),
            _metric_card("Win rate", _percent(perf.win_rate, digits=1), "Not enough alone to prove an edge", "green" if perf.win_rate >= 50 else "gold"),
            _metric_card("Total P&L", _money(perf.total_pnl), "Conservative simulated fills", "green" if perf.total_pnl >= 0 else "red"),
            _metric_card("Profit factor", "—" if perf.profit_factor is None else format_number(perf.profit_factor, digits=2), "Gross wins ÷ gross losses"),
            _metric_card("Expectancy", _money(perf.expectancy), "Average per completed trade", "green" if perf.expectancy > 0 else "red" if perf.expectancy < 0 else "gold"),
            _metric_card("Max drawdown", _price(perf.max_drawdown), f"Calls {_money(perf.calls_pnl)} · Puts {_money(perf.puts_pnl)}", "red" if perf.max_drawdown > 0 else "green"),
        ])
        p1, p2 = st.columns(2)
        p1.caption(f"Validation sample: {perf.closed_trades}/100 completed trades")
        p1.progress(min(1.0, perf.closed_trades / 100.0))
        p2.caption(f"Market sessions represented: {sessions}/20")
        p2.progress(min(1.0, sessions / 20.0))
        if trade is not None:
            c1, c2 = st.columns([1, 4])
            if c1.button("Close paper position", width="stretch"):
                try:
                    fresh = data_engine.collect()
                    outcome = paper_engine.manual_close(fresh, data_engine.last_option_chain)
                    st.session_state["latest_market_snapshot"] = fresh
                    st.session_state["latest_paper_result"] = outcome
                    st.rerun()
                except Exception as exc:
                    st.error(f"Manual paper close failed: {exc}")
            c2.caption("Manual close uses a fresh Schwab chain and the current bid. It never fabricates a fill.")

    with statistics_tab:
        _render_metric_grid([
            _metric_card("Validation sample", f"{perf.closed_trades}/100", f"Completed trades · sessions {sessions}/20", readiness_tone),
            _metric_card("Best setup so far", "—" if best_setup is None else str(best_setup.get("Setup")), "—" if best_setup is None else f"{best_setup.get('Side')} · exp {_money(float(best_setup.get('Expectancy') or 0.0))}", "green" if best_setup is not None and float(best_setup.get('Expectancy') or 0.0) > 0 else "gold"),
            _metric_card("Weakest setup so far", "—" if weakest_setup is None else str(weakest_setup.get("Setup")), "—" if weakest_setup is None else f"{weakest_setup.get('Side')} · exp {_money(float(weakest_setup.get('Expectancy') or 0.0))}", "red" if weakest_setup is not None and float(weakest_setup.get('Expectancy') or 0.0) < 0 else "gold"),
            _metric_card("Fill model", "ASK IN / BID OUT", "Spread + fees + conservative exits", "blue"),
            _metric_card("Managed / shadow", f"{simulation_config.get('managed_daily_trade_limit', 25)} managed/day", "Unlimited unique shadow episodes", "blue"),
            _metric_card("Architecture freeze", active_profile_label, "Only change rules with evidence", "gold"),
        ])
        side_breakdown, time_breakdown = database.paper_breakdown()
        b1, b2 = st.columns(2)
        with b1:
            st.caption(f"Average winner {_money(perf.average_winner)} · average loser {_money(perf.average_loser)}")
            st.dataframe(pd.DataFrame(side_breakdown), hide_index=True, width="stretch")
        with b2:
            st.caption("Performance by entry time (ET)")
            st.dataframe(pd.DataFrame(time_breakdown), hide_index=True, width="stretch")
        if setup_rollup:
            st.caption("Performance by entry trigger")
            st.dataframe(pd.DataFrame(setup_rollup), hide_index=True, width="stretch")

    with review_tab:
        _render_trade_review(trades)

    with journal_tab:
        trades_tab, events_tab = st.tabs(["Trades", "Grouped event log"])
        with trades_tab:
            if trades:
                frame = pd.DataFrame(trades)
                st.dataframe(frame, hide_index=True, width="stretch")
                with st.expander("Advanced exports · raw final-trades CSV", expanded=False):
                    st.caption("The Compact Analysis Package is the primary export. Use this only when you specifically need the legacy flat final-trades table.")
                    st.download_button("Download raw paper trades CSV", frame.to_csv(index=False).encode(), "latino_market_club_paper_trades.csv", "text/csv")
            else:
                st.info("No paper trades yet.")
        with events_tab:
            grouped_events = _group_paper_events(events)
            if grouped_events:
                st.dataframe(pd.DataFrame(grouped_events), hide_index=True, width="stretch")
            else:
                st.info("No paper events yet.")



def _render_review_center() -> None:
    st.markdown("### Complete Review Center")
    st.caption(
        "One compact, upload-ready date-range ZIP with everything needed to evaluate managed entries, shadow trades, "
        "rejected opportunities, trade management, exits, post-exit follow-through, data health and the exact configuration used."
    )

    available_start, available_end = available_review_dates(database)
    today_et = as_eastern(datetime.now(timezone.utc)).date()
    default_end = available_end or today_et
    default_start = available_start or default_end
    preset = st.selectbox(
        "Review period",
        ["Today", "Previous recorded day", "This week", "Last week", "This month", "Last 30 days", "All recorded data", "Custom range"],
        index=0,
        key="review_center_preset",
    )

    if preset == "Today":
        start_date = end_date = today_et
    elif preset == "Previous recorded day":
        candidates = [item for item in recorded_review_dates(database, 500) if item < today_et]
        start_date = end_date = candidates[0] if candidates else default_end
    elif preset == "This week":
        start_date = today_et - timedelta(days=today_et.weekday())
        end_date = today_et
    elif preset == "Last week":
        this_monday = today_et - timedelta(days=today_et.weekday())
        end_date = this_monday - timedelta(days=1)
        start_date = end_date - timedelta(days=6)
    elif preset == "This month":
        start_date = today_et.replace(day=1)
        end_date = today_et
    elif preset == "Last 30 days":
        start_date = today_et - timedelta(days=29)
        end_date = today_et
    elif preset == "All recorded data":
        start_date, end_date = default_start, default_end
    else:
        # These widgets already live inside the auto-refresh fragment, so Streamlit
        # reruns this fragment automatically when either date changes. Do NOT force
        # a full-app rerun here: aborting the fragment before both widgets are rebuilt
        # causes Streamlit to clean up their widget state and resets the chosen date.
        for state_key, fallback in (("review_custom_start", default_start), ("review_custom_end", default_end)):
            state_value = st.session_state.get(state_key)
            if not isinstance(state_value, date):
                st.session_state[state_key] = fallback
        c1, c2 = st.columns(2)
        start_date = c1.date_input(
            "Start date (ET)",
            format="MM/DD/YYYY",
            key="review_custom_start",
            help="First trading date to include. Any calendar date is allowed.",
        )
        end_date = c2.date_input(
            "End date (ET)",
            format="MM/DD/YYYY",
            key="review_custom_end",
            help="Last trading date to include. Any calendar date is allowed.",
        )

    if end_date < start_date:
        st.error("End date must be on or after the start date.")
        return

    st.caption(f"Selected range: {human_date(start_date)} → {human_date(end_date)} · US Eastern Time")

    try:
        preview = preview_review_range(database, start_date, end_date)
    except Exception as exc:
        st.error(f"Could not inspect this review range: {exc}")
        return

    _render_metric_grid([
        _metric_card("Date range", f"{human_date(start_date)} → {human_date(end_date)}", "US Eastern Time", "blue"),
        _metric_card("Managed trades", str(preview.managed_trades), "Final trades + complete lifecycle evidence", "green" if preview.managed_trades else "gold"),
        _metric_card("Shadow trades", str(preview.shadow_trades), "Unlimited unique testing episodes", "blue"),
        _metric_card("Opportunities", str(preview.significant_opportunities), "Qualified, armed, rejected and re-entry evidence", "gold"),
        _metric_card("Sessions", str(preview.trading_sessions), "Trading days represented", "green" if preview.trading_sessions else "gold"),
        _metric_card("Output", "1 compact ZIP", "Meaningful evidence without repeated raw blobs", "blue"),
    ])

    with st.expander("Everything included in the package", expanded=False):
        st.markdown(
            """
- Final managed trades with P&L, R, MFE, MAE and profit capture
- Exact entry-decision snapshot and configuration hash
- Twenty minutes of pre-entry decisions through fifteen minutes after exit, sampled every ten seconds plus every state change
- Option bid/ask, stop, defense and management timeline sampled every five seconds plus every meaningful change
- Entry, stop, defense, safety and exit event logs
- Five-, ten- and fifteen-minute post-exit follow-through
- Shadow trades and shadow events
- Deduplicated qualified, armed, rejected and re-entry episodes with one-minute continuation samples
- Scalar data-health and market context, sampled once per minute or every ten seconds during trade windows
- Deduplicated agent decisions, signals and risk decisions
- One self-contained HTML review for every managed trade
- The exact configuration files and every configuration hash used in the range
            """
        )

    generation_key = f"{start_date.isoformat()}::{end_date.isoformat()}"
    if st.button("Generate Compact Analysis Package", type="primary", width="stretch", key="generate_complete_review_package"):
        try:
            with st.spinner("Building the complete evidence package…"):
                package = build_complete_review_package(database, PROJECT_ROOT, start_date, end_date)
            st.session_state["complete_review_package"] = {
                "key": generation_key,
                "name": package.file_name,
                "payload": package.payload,
            }
            size_mb = len(package.payload) / (1024 * 1024)
            st.success(
                f"Package ready: {size_mb:,.1f} MB · {package.preview.managed_trades} managed trades, "
                f"{package.preview.shadow_trades} shadow trades and "
                f"{package.preview.significant_opportunities} raw significant observations compacted into review episodes."
            )
        except Exception as exc:
            logging.exception("Complete review package generation failed")
            st.error(f"Could not generate the review package: {exc}")

    cached = st.session_state.get("complete_review_package")
    if isinstance(cached, dict) and cached.get("key") == generation_key:
        st.download_button(
            "Download Compact Analysis Package",
            data=cached["payload"],
            file_name=str(cached["name"]),
            mime="application/zip",
            width="stretch",
            key="download_complete_review_package",
        )
        size_mb = len(cached["payload"]) / (1024 * 1024)
        st.caption(f"Upload-ready size: {size_mb:,.1f} MB. Start with summary.html; individual trade reports are in trade_reports/.")
    else:
        st.info("Generate the package once, then download the single compact ZIP. Full raw snapshots remain safely in the local journal and are not deleted.")

def _render_trade_review(trades: list[dict[str, object]]) -> None:
    if not trades:
        st.info("No paper trades yet.")
    else:
        options = {int(item['id']): item for item in trades}
        selected_id = st.selectbox(
            "Select a trade to review",
            options=list(options.keys()),
            format_func=lambda value: _trade_choice_label(options[value]),
            key='trade_review_select',
        )
        selected = database.get_paper_trade(int(selected_id))
        if selected is None:
            st.warning('Trade not found.')
        else:
            marks = database.paper_trade_marks(selected.id)
            stats = build_trade_review_stats(selected, marks)
            metrics = [
                _metric_card('Status', selected.status, selected.side),
                _metric_card('Held', format_duration(float(stats.get('held_minutes', 0)) * 60), selected.option_symbol),
                _metric_card('Realized P&L', _money(selected.realized_pnl), selected.exit_reason or 'Open trade', 'green' if (selected.realized_pnl or 0) > 0 else 'red' if (selected.realized_pnl or 0) < 0 else 'gold'),
                _metric_card('MFE', _money(stats.get('max_favorable_excursion_dollars')), 'Best option-bid runup', 'green'),
                _metric_card('MAE', _money(stats.get('max_adverse_excursion_dollars')), 'Worst option-bid drawdown', 'red'),
                _metric_card('Premium stop', _price(selected.current_stop_option_price), f"Initial {_price(selected.initial_stop_option_price)} · Entry {_price(selected.entry_option_price)}", 'green' if selected.current_stop_option_price > selected.entry_option_price else 'gold')
            ]
            _render_metric_grid(metrics)
            if not marks:
                st.warning('This trade has no per-update review marks. That usually means it was created before the trade-review module was added, or it opened and closed before the app could collect intermediate marks.')
            chart_controls = st.columns([1.25, 0.85, 0.85, 0.95])
            review_mode_label = chart_controls[0].selectbox(
                "Chart mode",
                options=["Trade Detail", "Session / Multi-Day"],
                index=0,
                key=f"review_mode_{selected.id}",
            )
            timeframe_minutes = chart_controls[1].selectbox(
                "Candle timeframe",
                options=[2, 5, 15, 30, 60],
                index=1,
                format_func=lambda value: f"{value} min",
                key=f"review_timeframe_{selected.id}",
            )
            lookback_days = chart_controls[2].selectbox(
                "Chart history",
                options=[1, 3, 7],
                index=0,
                format_func=lambda value: f"{value} trading day" if value == 1 else f"{value} trading days",
                key=f"review_lookback_{selected.id}",
                disabled=review_mode_label == "Trade Detail",
            )
            pre_window = chart_controls[3].selectbox(
                "Pre-entry context",
                options=[10, 20, 30],
                index=1,
                format_func=lambda value: f"{value} minutes",
                key=f"review_window_{selected.id}",
                disabled=review_mode_label != "Trade Detail",
            )
            review_mode = "TRADE_DETAIL" if review_mode_label == "Trade Detail" else "MULTI_DAY"
            effective_lookback = 1 if review_mode == "TRADE_DETAIL" else int(lookback_days)
            st.caption(
                "Trade Detail focuses on the selected entry, stop evolution and exit. "
                "Session / Multi-Day displays the full 1/3/7-day QQQ chart with every paper buy and sell in that window. "
                "EMA/SMA colors: EMA 9 green · EMA 20 red · SMA 50 yellow · SMA 200 purple · VWAP pink."
            )
            try:
                underlying = load_trade_underlying_frame(
                    broker,
                    selected,
                    timeframe_minutes=int(timeframe_minutes),
                    lookback_trading_days=effective_lookback,
                )
            except Exception as exc:
                underlying = pd.DataFrame()
                st.warning(f"Could not load QQQ history for the review chart: {exc}")
            if not underlying.empty or marks:
                st.caption(
                    "Interactive chart: drag to zoom, double-click to reset, click legend items to hide overlays, "
                    "and use the camera icon to save a PNG."
                )
                qqq_chart, option_chart = build_trade_review_charts(
                    selected,
                    marks,
                    underlying,
                    pre_entry_minutes=int(pre_window),
                    timeframe_minutes=int(timeframe_minutes),
                    lookback_trading_days=effective_lookback,
                    review_mode=review_mode,
                    all_trades=trades,
                )
                price_tab, option_tab = st.tabs(["QQQ market review", "Selected option execution"])
                with price_tab:
                    st.plotly_chart(
                        qqq_chart,
                        width="stretch",
                        config=plotly_config(),
                        key=(
                            f"qqq_review_{selected.id}_{review_mode}_{timeframe_minutes}_"
                            f"{effective_lookback}_{pre_window}"
                        ),
                    )
                with option_tab:
                    st.plotly_chart(
                        option_chart,
                        width="stretch",
                        config=plotly_config(),
                        key=f"option_review_{selected.id}_{review_mode}_{timeframe_minutes}",
                    )
                with st.expander("Advanced exports · selected trade only", expanded=False):
                    st.caption("The Compact Analysis Package is the primary export. These are optional one-trade files for quick manual sharing.")
                    d1, d2 = st.columns(2)
                    d1.download_button(
                        "Download selected-trade HTML",
                        build_trade_review_html(selected, qqq_chart, option_chart),
                        file_name=(
                            f"latino_market_club_trade_{selected.id}_{timeframe_minutes}m_"
                            f"{effective_lookback}d_review.html"
                        ),
                        mime="text/html",
                        key=(
                            f"download_review_html_{selected.id}_{review_mode}_"
                            f"{timeframe_minutes}_{effective_lookback}"
                        ),
                        width="stretch",
                    )
                    if marks:
                        d2.download_button(
                            "Download selected-trade marks CSV",
                            pd.DataFrame(marks).to_csv(index=False).encode(),
                            file_name=f"latino_market_club_trade_{selected.id}_marks.csv",
                            mime="text/csv",
                            key=f"download_review_marks_{selected.id}",
                            width="stretch",
                        )
            e1, e2 = st.columns([1.2, 1])
            with e1:
                trade_events = database.paper_events_for_trade(selected.id, 300)
                st.caption('Trade event log')
                if trade_events:
                    st.dataframe(pd.DataFrame(trade_events), hide_index=True, width="stretch")
                else:
                    st.info('No event log rows for this trade.')
            with e2:
                st.caption('Trade summary')
                summary_rows = [
                    {'Field': 'Contract', 'Value': selected.option_symbol},
                    {'Field': 'Named setup', 'Value': selected.setup_name},
                    {'Field': 'Market regime', 'Value': f"{selected.regime_name} ({_percent(selected.regime_confidence, digits=0)})"},
                    {'Field': 'Last defense state', 'Value': f"{selected.defense_level} ({format_score(selected.defense_score, digits=0)})"},
                    {'Field': 'Entry time', 'Value': human_datetime(selected.opened_at, include_seconds=True)},
                    {'Field': 'Exit time', 'Value': '—' if selected.closed_at is None else human_datetime(selected.closed_at, include_seconds=True)},
                    {'Field': 'Underlying entry', 'Value': _price(selected.entry_underlying_price)},
                    {'Field': 'Underlying exit', 'Value': '—' if selected.exit_underlying_price is None else _price(selected.exit_underlying_price)},
                    {'Field': 'Option entry', 'Value': _price(selected.entry_option_price)},
                    {'Field': 'Option exit', 'Value': '—' if selected.exit_option_price is None else _price(selected.exit_option_price)},
                    {'Field': 'Structure kind', 'Value': selected.structure_kind or '—'},
                    {'Field': 'Structure exit', 'Value': '—' if selected.structure_exit_price is None else _price(selected.structure_exit_price)},
                ]
                st.dataframe(pd.DataFrame(summary_rows, dtype=str), hide_index=True, width="stretch")



def _redact_accounts(accounts):
    redacted = []
    for account in accounts:
        item = dict(account)
        securities = dict(item.get("securitiesAccount", {}))
        number = str(securities.get("accountNumber", ""))
        if number:
            securities["accountNumber"] = "****" + number[-4:]
        item["securitiesAccount"] = securities
        redacted.append(item)
    return redacted


def _render_system_tools() -> None:
    broker_tab, developer_tab = st.tabs(["Broker", "Advanced tools"])
    with broker_tab:
        c1, c2, c3 = st.columns(3)
        if c1.button("Test connection", width="stretch"):
            try:
                health = broker.healthcheck(); quote = broker.get_quote("QQQ")
                database.set_state("market_data_last_success_utc", datetime.now(timezone.utc).isoformat())
                database.set_state("market_data_last_provider", settings.broker_provider)
                database.set_state("market_data_last_error_utc", "")
                st.success(health["message"]); st.json({"symbol": quote.symbol, "price": _price(quote.price), "timestamp": human_datetime(quote.timestamp, include_seconds=True)})
            except Exception as exc:
                database.set_state("market_data_last_error_utc", datetime.now(timezone.utc).isoformat())
                st.error(str(exc))
        if c2.button("Masked account", width="stretch"):
            try:
                st.json(_redact_accounts(broker.get_accounts(include_positions=True)))
            except Exception as exc:
                st.error(str(exc))
        if c3.button("Compact option chain", width="stretch"):
            try:
                chain = broker.get_option_chain("QQQ", strike_count=5)
                st.json({"underlyingPrice": chain.get("underlyingPrice"), "numberOfContracts": chain.get("numberOfContracts")})
            except Exception as exc:
                st.error(str(exc))
        st.info("All trading and strategy controls are now in the dedicated ⚙ Configuration Center tab.")
    with developer_tab:
        with st.expander("Reset paper history", expanded=False):
            confirm = st.checkbox("I understand this permanently deletes simulated trades and statistics", key="reset_confirm")
            if st.button("Reset paper account", disabled=not confirm):
                database.reset_paper_trading(); st.success("Paper history reset."); st.rerun()
        with st.expander("Manual baseline strategy test", expanded=False):
            c1, c2, c3, c4 = st.columns(4)
            qqq_price = c1.number_input("QQQ price", value=582.15, step=0.01)
            qqq_vwap = c2.number_input("QQQ VWAP", value=581.80, step=0.01)
            ema9 = c3.number_input("EMA 9", value=581.95, step=0.01)
            ema20 = c4.number_input("EMA 20", value=581.60, step=0.01)
            c5, c6, c7 = st.columns(3)
            breadth = c5.number_input("Breadth %", 0.0, 100.0, 65.0)
            vix_change = c6.number_input("VIX change %", value=-0.5, step=0.1)
            spx_confirm = c7.checkbox("SPX above VWAP", value=True)
            if st.button("Analyze and journal"):
                context = MarketContext(datetime.now(timezone.utc), float(qqq_price), float(qqq_vwap), float(ema9), float(ema20), bool(spx_confirm), float(breadth), float(vix_change))
                signal = orchestrator.analyze(context); st.write(f"{signal.action.value} — {_percent(signal.confidence, digits=1)}"); st.caption(signal.reason)


def _gex_money(value: float | None) -> str:
    if value is None:
        return "—"
    absolute = abs(value)
    if absolute >= 1_000_000_000:
        return f"{format_money(value / 1_000_000_000, signed=True)}B"
    return f"{format_money(value / 1_000_000, signed=True, digits=1)}M"


def _distance_text(price: float, level: float | None, atr: float) -> str:
    if level is None:
        return "Unavailable"
    distance = level - price
    return f"{format_number(distance, digits=2, signed=True)} points · {format_number(distance / max(atr, 0.01), digits=2, signed=True)} ATR"


def _render_gex_tab(snapshot: LiveMarketSnapshot, decision: AgentDecision) -> None:
    gex = snapshot.gex
    full_gex = snapshot.gex_full or gex
    if gex is None:
        st.warning("GEX proxy unavailable because the option chain did not return enough usable gamma and open-interest data.")
        return
    price = snapshot.qqq_quote.price
    atr = max(snapshot.qqq_5m.atr14, 0.01)
    buffer_multiple = float(gex_config.get("wall_buffer_atr_multiple", 0.10))
    call_status = wall_status(
        side="CALL", wall=gex.call_wall, price=price, completed_close=snapshot.qqq_5m.close,
        candle_high=snapshot.qqq_5m.last_high, candle_low=snapshot.qqq_5m.last_low, atr=atr, buffer_multiple=buffer_multiple,
    )
    put_status = wall_status(
        side="PUT", wall=gex.put_wall, price=price, completed_close=snapshot.qqq_5m.close,
        candle_high=snapshot.qqq_5m.last_high, candle_low=snapshot.qqq_5m.last_low, atr=atr, buffer_multiple=buffer_multiple,
    )
    up_pressure = breakout_pressure_score(
        direction="CALL", decision_score=decision.call_alignment, status=call_status, regime=gex.regime,
        adx=snapshot.qqq_5m.adx14, relative_volume=snapshot.qqq_5m.relative_volume,
    )
    down_pressure = breakout_pressure_score(
        direction="PUT", decision_score=decision.put_alignment, status=put_status, regime=gex.regime,
        adx=snapshot.qqq_5m.adx14, relative_volume=snapshot.qqq_5m.relative_volume,
    )
    regime_tone = "green" if gex.regime == "POSITIVE" else "red" if gex.regime == "NEGATIVE" else "gold"
    pressure_tone = "green" if gex.dealer_pressure_score >= 60 else "red" if gex.dealer_pressure_score <= 40 else "gold"
    _render_metric_grid([
        _metric_card("Trade GEX regime", gex.regime, f"0–{gex.maximum_dte}D · {_gex_money(gex.net_gex)}", regime_tone),
        _metric_card("Full-chain GEX", "—" if full_gex is None else full_gex.regime, "Unavailable" if full_gex is None else f"0–{full_gex.maximum_dte}D · {_gex_money(full_gex.net_gex)}", "green" if full_gex is not None and full_gex.regime == "POSITIVE" else "red" if full_gex is not None and full_gex.regime == "NEGATIVE" else "gold"),
        _metric_card("Modeled zero gamma", "—" if gex.modeled_zero_gamma is None else _price(gex.modeled_zero_gamma), "IV-repriced gamma curve", "gold"),
        _metric_card("Gamma slope", _gex_money(gex.gamma_slope), "Net-GEX change per $1 QQQ move"),
        _metric_card("Call wall", "—" if gex.call_wall is None else _price(gex.call_wall), f"{call_status} · strength {format_score(gex.call_wall_strength, digits=0)} · {_distance_text(price, gex.call_wall, atr)}", "green"),
        _metric_card("Put wall", "—" if gex.put_wall is None else _price(gex.put_wall), f"{put_status} · strength {format_score(gex.put_wall_strength, digits=0)} · {_distance_text(price, gex.put_wall, atr)}", "red"),
        _metric_card("Expected magnet", "—" if gex.magnet_strike is None else _price(gex.magnet_strike), "Distance-weighted gamma magnet proxy", "blue"),
        _metric_card("Dealer pressure", format_score(gex.dealer_pressure_score, digits=0), gex.dealer_pressure_label, pressure_tone),
        _metric_card("GEX confidence", format_score(gex.confidence_score, digits=0), f"{gex.confidence_label} · gamma {_percent(gex.gamma_coverage_percent, digits=0)} · IV {_percent(gex.iv_coverage_percent, digits=0)}", "green" if gex.confidence_score >= 80 else "gold"),
        _metric_card("Upside breakout pressure", format_score(up_pressure, digits=0), f"{call_status} · uses CALL trade score", "green" if up_pressure >= 70 else "gold"),
        _metric_card("Downside breakdown pressure", format_score(down_pressure, digits=0), f"{put_status} · uses PUT trade score", "red" if down_pressure >= 70 else "gold"),
        _metric_card("Dominant strike", "—" if gex.dominant_gamma_strike is None else _price(gex.dominant_gamma_strike), "Largest absolute net GEX"),
        _metric_card("Coverage", format_integer(gex.contracts_used), f"{format_integer(gex.expirations_used)} expirations · {_price(gex.strike_span_low)}–{_price(gex.strike_span_high)}" if gex.strike_span_low is not None and gex.strike_span_high is not None else "Contracts used"),
    ])

    heatmap_tab, dashboard_tab, raw_tab = st.tabs(["Heatmap", "Decision dashboard", "Raw GEX data"])
    with heatmap_tab:
        source_gex = full_gex or gex
        cells = [
            {"Expiration": f"{human_date(cell.expiration_date)} ({cell.days_to_expiration}DTE)", "Strike": cell.strike, "Net GEX $M": cell.net_gex / 1_000_000}
            for cell in source_gex.heatmap
            if abs(cell.strike - price) <= max(20.0, 8.0 * atr)
        ]
        if cells:
            frame = pd.DataFrame(cells)
            pivot = frame.pivot_table(index="Strike", columns="Expiration", values="Net GEX $M", aggfunc="sum", fill_value=0.0).sort_index(ascending=False)
            try:
                styled = pivot.style.background_gradient(cmap="RdYlGn", axis=None).format("{:+.1f}")
                st.dataframe(styled, width="stretch", height=620)
            except Exception:
                st.dataframe(pivot.round(1), width="stretch", height=620)
            st.caption("Green is positive call-dominant exposure; red is negative put-dominant exposure. Values are $M per estimated 1% QQQ move.")
        else:
            st.info("No heatmap cells were available near the current QQQ price.")
    with dashboard_tab:
        d1, d2 = st.columns(2)
        with d1:
            st.markdown("**Call-wall interpretation**")
            st.write(f"Status: **{call_status}**")
            st.write(f"Wall: **{('—' if gex.call_wall is None else _price(gex.call_wall))}**")
            st.write(f"Strength: **{format_score(gex.call_wall_strength)}**")
            st.write(f"Distance: **{_distance_text(price, gex.call_wall, atr)}**")
            st.write(f"Upside pressure score: **{format_score(up_pressure)}**")
        with d2:
            st.markdown("**Put-wall interpretation**")
            st.write(f"Status: **{put_status}**")
            st.write(f"Wall: **{('—' if gex.put_wall is None else _price(gex.put_wall))}**")
            st.write(f"Strength: **{format_score(gex.put_wall_strength)}**")
            st.write(f"Distance: **{_distance_text(price, gex.put_wall, atr)}**")
            st.write(f"Downside pressure score: **{format_score(down_pressure)}**")
        p1, p2, p3 = st.columns(3)
        p1.caption(f"Dealer pressure · {format_score(gex.dealer_pressure_score, digits=0)}")
        p1.progress(min(1.0, gex.dealer_pressure_score / 100.0))
        p2.caption(f"Upside breakout pressure · {format_score(up_pressure, digits=0)}")
        p2.progress(min(1.0, up_pressure / 100.0))
        p3.caption(f"Downside breakdown pressure · {format_score(down_pressure, digits=0)}")
        p3.progress(min(1.0, down_pressure / 100.0))
        st.info("Breakout pressure is a transparent rule score, not a statistically calibrated probability. Expected magnet, dealer pressure and zero gamma are model outputs, not observed dealer books.")
    with raw_tab:
        trade_raw, full_raw = st.tabs([f"Trade horizon 0–{gex.maximum_dte}D", f"Full horizon 0–{(full_gex or gex).maximum_dte}D"])
        for tab, source in ((trade_raw, gex), (full_raw, full_gex or gex)):
            with tab:
                rows = [
                    {
                        "Strike": level.strike,
                        "Call GEX $M": round(level.call_gex / 1_000_000, 2),
                        "Put GEX $M": round(level.put_gex / 1_000_000, 2),
                        "Net GEX $M": round(level.net_gex / 1_000_000, 2),
                        "Call OI": level.call_open_interest,
                        "Put OI": level.put_open_interest,
                    }
                    for level in sorted(source.levels, key=lambda item: abs(item.net_gex), reverse=True)
                ]
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=620)
    st.caption(gex.methodology + f" Trade decisions use 0–{gex.maximum_dte}D exposure; the BullFlow-style comparison heatmap uses 0–{(full_gex or gex).maximum_dte}D. Open interest identifies outstanding contracts but does not reveal which side dealers hold, so all positioning language remains explicitly labeled as a proxy.")


def _active_config_bundle() -> dict[str, dict[str, object]]:
    return {
        "risk": dict(risk_config),
        "simulation": dict(simulation_config),
        "options": dict(option_config),
        "strategy": dict(strategy_config),
        "gex": dict(gex_config),
        "data": dict(data_config),
    }


def _render_market_brain(snapshot: LiveMarketSnapshot, decision: AgentDecision) -> None:
    regime = classify_market_regime(snapshot, strategy_config, now=snapshot.collected_at)
    history = []
    for row in database.recent_market_snapshot_payloads(20):
        try:
            row_time = datetime.fromisoformat(str(row.get("collected_at")))
            if row_time.tzinfo is None:
                row_time = row_time.replace(tzinfo=timezone.utc)
            if row_time.astimezone(timezone.utc) < snapshot.collected_at.astimezone(timezone.utc):
                history.append(row)
        except Exception:
            continue
    setups = evaluate_entry_setups(
        snapshot, decision, regime, history,
        strategy_config=strategy_config, simulation_config=simulation_config,
    )
    active = [item for item in setups if item.state in {"TRIGGERED", "ARMED"}]
    best = max(active or list(setups), key=lambda item: item.score)
    m1, m2, m3 = st.columns(3)
    m1.metric("Market structure", decision.market_phase.replace("_", " "), f"Trend confidence {_percent(decision.trend_confidence, digits=0)}")
    m2.metric("Best current setup", best.display_name, f"{best.state} · {format_score(best.score, digits=0)}")
    m3.metric("Waiting for", best.waiting_for or best.trigger_detail or "No valid trigger")
    rows = [{
        "Setup": item.display_name, "Side": item.side, "Status": item.state, "Score": item.score,
        "Why": item.reason, "Next requirement": item.waiting_for or item.trigger_detail,
    } for item in setups]
    with st.expander("See what the entry brain is watching", expanded=bool(active)):
        st.caption("The 15m/5m structure owns the durable trend. The 2m/1m charts classify pullback versus resumption. Weighted scores remain context, not the trend definition.")
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Regime evidence: " + " · ".join(regime.reasons))



def _render_snapshot(snapshot: LiveMarketSnapshot, decision: AgentDecision, result: PaperEngineResult | None) -> None:
    _status_strip(snapshot, decision, result)
    _render_active_trade_card(snapshot)
    _render_dashboard_overview(snapshot, decision, result)

    paper_tab, decision_tab, context_tab, research_tab, gex_tab, settings_tab, gate_tab, indicators_tab, history_tab, system_tab = st.tabs(["Paper trader", "Trade checklist", "Market map", "Validation / Research", "GEX", "⚙ Configuration Center", "Data gate", "Indicators", "Market history", "System tools"])
    with paper_tab:
        _render_paper_tab(snapshot)
    with decision_tab:
        _render_decision_tab(decision, result)
    with context_tab:
        _render_context_v2_tab(snapshot, decision)
    with research_tab:
        render_research_lab(database)
    with gex_tab:
        _render_gex_tab(snapshot, decision)
    with settings_tab:
        render_configuration_center(project_root=PROJECT_ROOT, database=database, bundle=_active_config_bundle())
    with gate_tab:
        st.markdown(_checks_html(snapshot), unsafe_allow_html=True)
        st.caption(f"Collected {_format_et(snapshot.collected_at)} · Quote {_format_et(snapshot.qqq_quote.timestamp)} · Latest 1m candle {_format_et(snapshot.qqq_1m.timestamp)} · Session close {_format_et(snapshot.session_close)}{' · EARLY CLOSE' if snapshot.early_close else ''}")
    with indicators_tab:
        st.dataframe(pd.DataFrame(_indicator_rows(snapshot)), hide_index=True, width="stretch")
    with history_tab:
        h1, h2 = st.tabs(["Snapshots", "Agent decisions"])
        with h1:
            recent = database.recent_market_snapshots(100)
            if recent:
                frame = pd.DataFrame(recent)
                frame["ready_for_analysis"] = frame["ready_for_analysis"].map({1: "PASS", 0: "BLOCK"})
                st.dataframe(frame, hide_index=True, width="stretch")
        with h2:
            recent = database.recent_agent_decisions(100)
            if recent:
                st.dataframe(pd.DataFrame(recent), hide_index=True, width="stretch")
    with system_tab:
        _render_system_tools()


settings = Settings.from_env()
configure_logging(settings.log_level, PROJECT_ROOT / "data" / "logs")
risk_config = load_json(settings.risk_config_path)
strategy_config = load_json(settings.strategy_config_path)
data_config = load_json(settings.data_config_path)
option_config = load_json(settings.option_config_path)
gex_config = load_json(settings.gex_config_path)
simulation_config = load_json(settings.simulation_config_path)
database = Database(settings.database_path)
strategy = QQQBaselineStrategy(strategy_config)
orchestrator = TradingOrchestrator(strategy, database)


@st.cache_resource
def broker_instance(provider: str):
    return SchwabBroker(settings) if provider == "schwab" else MockBroker()


broker = broker_instance(settings.broker_provider)
data_engine = MarketDataEngine(broker, risk_config, data_config, option_config, gex_config)
paper_engine = PaperTradingEngine(database, risk_config, simulation_config, option_config, strategy_config)
credentials_tone = "green" if settings.schwab_credentials_present else "red"
token_tone = "green" if settings.schwab_token_present else "red"
mode_tone = "green" if settings.trading_mode.value in {"SHADOW", "SIMULATED"} else "red"
kill_active = database.get_state("kill_switch", "false").lower() == "true"
kill_tone = "red" if kill_active else "green"
kill_label = "KILL ACTIVE" if kill_active else "KILL READY"
active_profile_label = database.get_state("active_config_profile", "Custom") or "Custom"

if settings.trading_mode.value == "LIVE":
    st.error("LIVE mode is blocked. This release contains no order placement, replacement or cancellation methods.")


def _read_realtime_state() -> dict:
    try:
        if not settings.realtime_state_path.exists():
            return {}
        return json.loads(settings.realtime_state_path.read_text())
    except Exception:
        return {}


def _read_remote_access() -> dict:
    try:
        path = PROJECT_ROOT / "data" / "runtime" / "remote_access.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _realtime_engine_active(state: dict) -> bool:
    engine = state.get("engine", {}) if isinstance(state, dict) else {}
    status = str(engine.get("status", "")).upper()
    if status not in {"STARTING", "BOOTSTRAPPING", "CONNECTING", "LIVE", "MOCK", "STALE", "RECONNECTING"}:
        return False
    updated = engine.get("updated_at")
    if not updated:
        return True
    try:
        stamp = datetime.fromisoformat(str(updated))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - stamp).total_seconds() < 30
    except Exception:
        return True


def _market_fragment() -> None:
    connection = derive_connection_status(
        provider=settings.broker_provider,
        credentials_present=settings.schwab_credentials_present,
        token_present=settings.schwab_token_present,
        last_success_utc=database.get_state("market_data_last_success_utc", ""),
        last_error_utc=database.get_state("market_data_last_error_utc", ""),
        poll_seconds=settings.shadow_poll_seconds,
    )
    auth_lifecycle = inspect_schwab_token(settings.schwab_token_path)
    realtime_state = _read_realtime_state()
    realtime_active = _realtime_engine_active(realtime_state)
    realtime_status = str(realtime_state.get("engine", {}).get("status", "OFFLINE")).upper()
    remote_access = _read_remote_access()
    remote_cockpit = str(remote_access.get("cockpit_url") or "")
    remote_dashboard = str(remote_access.get("dashboard_url") or "")
    current_kill = database.get_state("kill_switch", "false").lower() == "true"
    default_enabled = bool(simulation_config.get("paper_automation_enabled", True))
    persisted = database.get_state("paper_automation", "true" if default_enabled else "false").lower() == "true"

    st.markdown(
        _lmc_logo_wordmark(
            "v1.8.12.14 · REALTIME STREAMER · QQQ OPTIONS · SIMULATED",
            connection,
            realtime_status=realtime_status,
            paper_enabled=persisted,
            kill_active_now=current_kill,
        ),
        unsafe_allow_html=True,
    )

    if auth_lifecycle.state in {"EXPIRED", "REVOKED", "MISSING", "INVALID"}:
        st.error(f"{auth_lifecycle.label} · {auth_lifecycle.detail} {auth_lifecycle.action}")
    elif auth_lifecycle.state == "URGENT":
        st.warning(f"{auth_lifecycle.label} · {auth_lifecycle.detail} {auth_lifecycle.action}")
    elif auth_lifecycle.state == "WARNING":
        st.info(f"{auth_lifecycle.label} · {auth_lifecycle.detail} {auth_lifecycle.action}")

    rest_flash = st.session_state.pop("rest_snapshot_success_flash", None)
    if rest_flash:
        st.success(str(rest_flash))

    if "auto_refresh" not in st.session_state:
        st.session_state["auto_refresh"] = False

    manual_refresh = False
    auto_refresh = bool(st.session_state.get("auto_refresh", False))
    paper_enabled = persisted
    with st.expander("Controls & connections", expanded=False):
        st.caption("Emergency controls and connection details live here so the trading workspace stays focused.")
        c1, c2, c3, c4 = st.columns([1.15, .9, .9, 1.15], vertical_alignment="center")
        manual_refresh = c1.button("↻ REST snapshot", type="primary", width="stretch")
        auto_refresh = c2.toggle(
            f"Legacy {settings.shadow_poll_seconds}s",
            key="auto_refresh",
            disabled=realtime_active,
            help="Fallback polling only. Disabled while the event-driven engine is active.",
        )
        paper_enabled = c3.toggle("Paper automation", value=persisted, key="paper_toggle")
        if paper_enabled != persisted:
            database.set_state("paper_automation", str(paper_enabled).lower())
            st.rerun()

        kill_text = "Reset emergency stop" if current_kill else "Emergency stop"
        if c4.button(
            kill_text,
            width="stretch",
            help="Manual emergency only. Blocks new entries and flattens an open simulated position at the next valid bid. Temporary data problems use DATA WATCH/DEFENSE instead and do not latch the kill switch.",
        ):
            database.set_state("kill_switch", "false" if current_kill else "true")
            st.rerun()

        engine = realtime_state.get("engine", {}) if isinstance(realtime_state, dict) else {}
        health = realtime_state.get("health", {}) if isinstance(realtime_state, dict) else {}
        qqq = realtime_state.get("equities", {}).get("QQQ", {}) if isinstance(realtime_state, dict) else {}
        d1, d2, d3, d4, d5 = st.columns(5)
        d1.metric("Engine", realtime_status)
        d2.metric("QQQ age", f"{qqq.get('age_ms', '—')} ms")
        d3.metric("Decision latency", f"{engine.get('last_decision_latency_ms', '—')} ms")
        d4.metric("Data gate", "READY" if health.get("ready") else "BLOCKED")
        auth_value = auth_lifecycle.label.replace("AUTH ", "")
        d5.metric("Schwab auth", auth_value, auth_lifecycle.detail)
        st.caption(
            f"Provider: {connection.provider_label.replace('DATA: ', '')} · OAuth: {connection.oauth_label.replace('OAUTH: ', '')} · Token: {auth_lifecycle.label} · "
            f"Profile: {active_profile_label} · {simulation_config.get('contracts_per_trade', 2)} contracts/trade · "
            f"{simulation_config.get('managed_daily_trade_limit', 25)} managed trades/day · unlimited shadow research · live execution locked"
        )
        auth_action, auth_refresh, auth_note = st.columns([1.15, .8, 2.05], vertical_alignment="center")
        auth_button_type = "primary" if auth_lifecycle.state in {"URGENT", "EXPIRED", "MISSING", "INVALID"} else "secondary"
        if auth_action.button(
            "🔐 REAUTHORIZE SCHWAB",
            type=auth_button_type,
            width="stretch",
            help="Opens Schwab authorization in Terminal on the Mac running Agent Trader. The realtime engine is paused and restarted safely by the workflow.",
        ):
            launched, message = launch_schwab_reauthorization(PROJECT_ROOT)
            if launched:
                st.session_state["schwab_reauth_launched"] = True
                st.info(message)
            else:
                st.error(message)
        if auth_refresh.button("↻ CHECK AUTH", width="stretch", help="Re-read the local Schwab token after the authorization workflow finishes."):
            st.rerun()
        auth_note.caption(
            "Reauthorization runs locally on the Mac. Finish the Schwab browser approval, wait for SUCCESS in Terminal, then click CHECK AUTH."
        )
        links = ["Local console: http://127.0.0.1:8765"]
        if remote_cockpit:
            links.append(f"iPhone console: {remote_cockpit}")
        if remote_dashboard:
            links.append(f"Full remote dashboard: {remote_dashboard}")
        st.caption(" · ".join(links))

    engine = realtime_state.get("engine", {}) if isinstance(realtime_state, dict) else {}
    health = realtime_state.get("health", {}) if isinstance(realtime_state, dict) else {}
    qqq = realtime_state.get("equities", {}).get("QQQ", {}) if isinstance(realtime_state, dict) else {}
    if realtime_active and (realtime_status not in {"LIVE", "MOCK"} or not health.get("ready")):
        blocker = health.get("reason") or health.get("blocker") or "Review the Health and Data Gate panels."
        st.warning(
            f"Engine {realtime_status} · Data gate {'READY' if health.get('ready') else 'BLOCKED'} · "
            f"QQQ age {qqq.get('age_ms', '—')} ms · {blocker}"
        )
    elif not realtime_active:
        st.warning("The persistent real-time engine is offline. Start Agent Trader before relying on this monitor.")

    now_epoch = time.time()
    last_auto = float(st.session_state.get("last_auto_collect_epoch", 0.0))
    auto_due = auto_refresh and (now_epoch - last_auto >= max(10, settings.shadow_poll_seconds - 3))
    if manual_refresh or (not realtime_active and auto_due):
        try:
            spinner_text = (
                "Collecting a monitor/research REST snapshot..."
                if realtime_active
                else "Collecting market data and running the paper agent..."
            )
            with st.spinner(spinner_text):
                snapshot = data_engine.collect()
                database.set_state("market_data_last_success_utc", datetime.now(timezone.utc).isoformat())
                database.set_state("market_data_last_provider", settings.broker_provider)
                database.set_state("market_data_last_error_utc", "")
                current_kill = database.get_state("kill_switch", "false").lower() == "true"
                decision = evaluate_shadow_snapshot(
                    snapshot, risk_config, strategy_config,
                    kill_switch_active=current_kill, gex_config=gex_config,
                    brain_state=_load_market_brain_state(),
                )

                if realtime_active:
                    # The persistent engine exclusively owns trade decisions and paper execution.
                    # This REST cycle only hydrates the Streamlit monitor/research pages.
                    result = None
                else:
                    _persist_market_brain_state(decision)
                    database.record_market_snapshot(snapshot)
                    database.record_agent_decision(decision)
                    enabled = settings.trading_mode.value == "SIMULATED" and paper_enabled
                    result = paper_engine.process(
                        snapshot, decision, data_engine.last_option_chain,
                        kill_switch_active=current_kill, enabled=enabled,
                    )
                    try:
                        record_research_cycle(
                            database, snapshot, decision, result,
                            strategy_config=strategy_config, simulation_config=simulation_config,
                            config_bundle=_active_config_bundle(),
                        )
                        st.session_state.pop("research_recording_error", None)
                    except Exception as research_exc:
                        logging.exception("Research recorder failed")
                        st.session_state["research_recording_error"] = str(research_exc)

                st.session_state["latest_market_snapshot"] = snapshot
                st.session_state["latest_agent_decision"] = decision
                st.session_state["latest_paper_result"] = result
                st.session_state["last_auto_collect_epoch"] = now_epoch
                if realtime_active:
                    st.session_state["rest_snapshot_success_flash"] = (
                        "REST monitor/research snapshot loaded. The real-time engine remains the only trade-decision owner."
                    )
                    # The connection badge was rendered before this REST cycle.
                    # Rerun once so cleared error timestamps and fresh success are
                    # reflected immediately instead of leaving a stale red badge.
                    st.rerun()
        except Exception as exc:
            database.set_state("market_data_last_error_utc", datetime.now(timezone.utc).isoformat())
            logging.exception("Market snapshot cycle failed")
            st.error("Snapshot failed. The previous valid snapshot and real-time engine state were preserved.")
            st.caption(str(exc))

    snapshot = st.session_state.get("latest_market_snapshot")
    decision = st.session_state.get("latest_agent_decision")
    result = st.session_state.get("latest_paper_result")
    if snapshot is not None:
        if decision is None:
            decision = evaluate_shadow_snapshot(
                snapshot, risk_config, strategy_config,
                kill_switch_active=current_kill, gex_config=gex_config,
                brain_state=_load_market_brain_state(),
            )
        _render_snapshot(snapshot, decision, result)
    else:
        _paper_bar(database.get_open_paper_trade(), result)
        _render_metric_grid([
            _metric_card("Data provider", connection.provider_label.replace("DATA: ", ""), connection.detail, connection.provider_tone),
            _metric_card("Credentials", "PRESENT" if settings.schwab_credentials_present else "MISSING", "Private .env", credentials_tone),
            _metric_card("Schwab auth", auth_lifecycle.label, auth_lifecycle.detail, auth_lifecycle.tone),
            _metric_card("Strike rule", "ITM / ATM", "Nearest required strike", "gold"),
            _metric_card("Max contracts", str(risk_config["max_contracts_per_trade"]), "Hard limit"),
            _metric_card("Live execution", "LOCKED", "Simulation only", "red"),
        ])
        st.markdown('<div class="fat-banner wait"><div><div class="fat-banner-title">AUTOMATIC PAPER TRADER READY</div><div class="fat-banner-detail">Auto refresh is enabled by default in SIMULATED mode. The first cycle will validate data before any simulated entry.</div></div><div class="fat-banner-side">NO REAL ORDERS</div></div>', unsafe_allow_html=True)
        start_tab, research_tab, settings_tab, tools_tab = st.tabs(["Start", "Validation / Research", "⚙ Configuration Center", "System tools"])
        with start_tab:
            st.info("Press Refresh to collect the first market snapshot. You can edit or load a strategy profile before starting.")
        with research_tab:
            render_research_lab(database)
        with settings_tab:
            render_configuration_center(project_root=PROJECT_ROOT, database=database, bundle=_active_config_bundle())
        with tools_tab:
            _render_system_tools()


fragment_decorator = getattr(st, "fragment", None)
if fragment_decorator is not None:
    fragment_decorator(run_every=f"{settings.shadow_poll_seconds}s")(_market_fragment)()
else:
    _market_fragment()

st.caption('Safety state: SIMULATED only · v1.8.12.14 REALTIME STREAMER · 15m/5m durable trend with 2m/1m pullback-resumption execution · persistent paper cockpit · conservative ask-entry/bid-exit paper fills · no broker order code.')
