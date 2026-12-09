"""Tab "Trades & Claude – History": Engine A's REAL MARKET (Upstox) trades only. Simulator data is excluded where it
is loaded (trades_core.load_real_trades), so no query or chart here can include it.

The dashboard itself (filters, KPIs, cumulative P&L, calendar / daily bars, drill-down with replay, Excel export) is
history_dashboard.render_history_dashboard, shared with the Trade Triggers History tab. This tab uses key_prefix "th"
(widget keys th_quick, th_origin, th_side, th_day, ...) and files named nifty_trades_<start>_to_<end>.xlsx.
No alerts / activity feed, trade-alert toasts or Claude status here: those stay on the Live tab.
"""
import streamlit as st

import history_dashboard as HD
import paths as P
import strategy_history as SH
import strategy_view as SV
import trades_core as TC

# kept for modules / tests that used them from here
QUICK, XLSX, quick_range, filters, kpi_cards = HD.QUICK, HD.XLSX, HD.quick_range, HD.filters, HD.kpi_cards
day_detail, _clicked, _select_chart = HD.day_detail, HD._clicked, HD._select_chart


@st.cache_data(show_spinner=False, max_entries=24)
def _load(data_dir, start, end, mtime):
    return TC.load_real_trades(start, end, data_dir)


def render(data_dir=None, today=None):
    import history_view
    data_dir = data_dir or P.DATA_DIR
    history_view.inject_css()
    st.markdown(SV.CSS, unsafe_allow_html=True)
    st.markdown("<div class='sa-title'>Trade history<small>Trades &amp; Claude – History · Engine A · real market "
                "(Upstox) only · simulator data excluded</small></div>", unsafe_allow_html=True)
    SV._ensure(data_dir, "LIVE")                         # archive finished LIVE days (never the simulator's)
    today = today or SH._now_ist().date()
    df = _load(data_dir, None, None, TC.data_mtime(data_dir))
    HD.render_history_dashboard(df, source="Trades & Claude", key_prefix="th", file_prefix="nifty_trades",
                                data_dir=data_dir, today=today)
