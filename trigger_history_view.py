"""Tab "Trade Triggers History": the automatic Trade Triggers paper trades, REAL MARKET (Upstox) only, on the same
dashboard as "Trades & Claude – History" (history_dashboard.render_history_dashboard), plus a trigger filter, a P&L by
trigger chart and a win rate per trigger table. Trades come through trigger_trades.py, which maps them to the standard
columns and drops simulator rows at load time. Widget keys start with "tt_hist"; Excel files are named
trade_triggers_<start>_to_<end>.xlsx. No alerts / activity or Claude status here.
"""
import os

import streamlit as st

import history_dashboard as HD
import history_store as HS
import history_view
import paths as P
import strategy_history as SH
import strategy_view as SV
import trigger_trades as TT


@st.cache_data(show_spinner=False, max_entries=8)
def _load(data_dir, mtime):
    return TT.load_real_trigger_trades(None, None, data_dir)


def _archive(data_dir):
    """Archive finished LIVE trigger days (cached like the old tab: history_view._ensure). Never the simulator's."""
    try:
        jm = os.path.getmtime(HS.paths(data_dir, TT.SOURCE)["journal"])
    except OSError:
        jm = 0.0
    now = HS._now_ist()
    history_view._ensure(data_dir, TT.SOURCE, jm, str(now.date()), now.time() >= HS.DAY_CLOSE)


def render(data_dir=None, today=None):
    data_dir = data_dir or P.DATA_DIR
    history_view.inject_css()
    st.markdown(SV.CSS, unsafe_allow_html=True)
    st.markdown("<div class='sa-title'>Trade Triggers History<small>automatic paper trades of every trigger · real "
                "market (Upstox) only · simulator data excluded</small></div>", unsafe_allow_html=True)
    _archive(data_dir)
    today = today or SH._now_ist().date()
    df = _load(data_dir, TT.data_mtime(data_dir))
    old = TT.pre_rupee(df)
    if len(old):
        days = ", ".join(HD.short_date(d) for d in sorted(old["date"].unique()))
        st.caption(f"{len(old)} older trade{'' if len(old) == 1 else 's'} ({days}) from before rupee P&L was recorded "
                   "are not counted here: they have no ₹ P&L or exit premium.")
    HD.render_history_dashboard(df, source="Trade Triggers", key_prefix="tt_hist", file_prefix="trade_triggers",
                                data_dir=data_dir, today=today, group_col="trigger", group_label="Trigger")
