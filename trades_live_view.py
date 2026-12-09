"""Tab "Trades & Claude – Live": today's Engine A session only (the session date of the live state, never the PC
clock). Redrawn on the page's normal auto-refresh.

  KPI cards      net today (realised + unrealised), realised, unrealised, capital now / peak today, trades, wins,
                 losses, win rate, open positions, best / worst trade   (trades_core.live_kpis)
  Open trades    instrument, strike, CE/PE, entry time / price, LTP, qty, current SL, target, live P&L
  Closed today   the day's closed trades
  Cumulative P&L markers per closed trade (same chart as the History tab) + the open P&L
  Live board     the self-updating component below: session chart, trade timeline, alerts & activity, Claude
"""
import pandas as pd
import streamlit as st

import strategy_charts as SC
import strategy_view as SV
import trades_charts as TCH
import trades_core as TC

GREEN, RED = SC.GREEN, SC.RED
rs, long_date = SC.rs, SC.long_date
EXIT_LABELS = SV.EXIT_LABELS
BOARD_HIDE = ("kpis", "open", "trades", "cum")        # shown by this tab in Streamlit instead


def _pc(x):
    return GREEN if (x or 0) > 0 else RED if (x or 0) < 0 else None


def _tint(df, col):
    def row(r):
        v = r.get(col)
        v = 0 if v is None or v != v else v
        c = "background-color:rgba(34,197,94,.10)" if v > 0 else "background-color:rgba(239,68,68,.11)" if v < 0 else ""
        return [c] * len(r)
    return df.style.apply(row, axis=1)


def _money(v):
    return "-" if v is None or v != v else (rs(v, True) if v else "₹0")


def _px(v):
    return "-" if v is None or v != v else f"{v:,.2f}"


def _hm(v):
    return str(v)[:5] if isinstance(v, str) else "-"


def kpi_cards(k):
    pf = lambda t: f"{t['option']} {rs(t['net'], True)}" if t else "-"
    SV._kpis([
        SV._kpi("Net P&L today", rs(k["net_total"], True), "realised + unrealised", _pc(k["net_total"])),
        SV._kpi("Realised P&L", rs(k["realised"], True), f"{k['trades']} closed · after charges", _pc(k["realised"])),
        SV._kpi("Unrealised P&L", rs(k["unrealised"], True), f"{k['open_positions']} open position"
                + ("" if k["open_positions"] == 1 else "s"), _pc(k["unrealised"])),
        SV._kpi("Capital deployed now", rs(k["capital_now"]), f"max today {rs(k['capital_peak'])}"),
        SV._kpi("Trades", str(k["trades"] + k["open_positions"]),
                f"<span style='color:{GREEN}'>{k['wins']} won</span> · <span style='color:{RED}'>{k['losses']} lost</span>"),
        SV._kpi("Win rate", "-" if k["win_rate"] is None else f"{k['win_rate']:.0f}%", "of closed trades",
                extra=SV._ring(k["win_rate"])),
        SV._kpi("Open positions", str(k["open_positions"]), "right now"),
        SV._kpi("Best trade", rs(k["best_trade"]["net"], True) if k["best_trade"] else "-",
                str((k["best_trade"] or {}).get("option") or "").replace("NIFTY ", ""),
                _pc((k["best_trade"] or {}).get("net"))),
        SV._kpi("Worst trade", rs(k["worst_trade"]["net"], True) if k["worst_trade"] else "-",
                str((k["worst_trade"] or {}).get("option") or "").replace("NIFTY ", ""),
                _pc((k["worst_trade"] or {}).get("net"))),
    ])


def open_table(op: pd.DataFrame):
    df = pd.DataFrame({"Instrument": op["option"], "Strike": op["strike"], "CE/PE": op["side"],
                       "Entry time": op["opened"].map(_hm), "Entry": op["entry"], "LTP": op["ltp"], "Qty": op["qty"],
                       "Current SL": op["sl"], "Target": op["target"], "Live P&L": op["net"]})
    sty = _tint(df, "Live P&L").format({"Strike": "{:,.0f}", "Entry": _px, "LTP": _px, "Qty": "{:,.0f}",
                                        "Current SL": _px, "Target": _px, "Live P&L": _money}, na_rep="-")
    SV._dataframe(sty)


def closed_table(cl: pd.DataFrame, extra_cols=()):
    """extra_cols: (column, header) pairs added at the end (the Trade Triggers History tab adds the trigger)."""
    df = pd.DataFrame({"Entry time": cl["opened"].map(_hm), "Exit time": cl["closed"].map(_hm),
                       "Instrument": cl["option"], "Strike": cl["strike"], "CE/PE": cl["side"], "Qty": cl["qty"],
                       "Entry": cl["entry"], "Exit": cl["exit_price"], "SL": cl["sl"], "Target": cl["target"],
                       "Exit reason": cl["exit_reason"].map(lambda v: EXIT_LABELS.get(v, v)),
                       "Gross": cl["gross"], "Charges": cl["charges"], "Net P&L": cl["net"], "Origin": cl["origin"]})
    for col, lab in extra_cols:
        df[lab] = cl[col] if col in cl.columns else None
    sty = _tint(df, "Net P&L").format({"Strike": "{:,.0f}", "Qty": "{:,.0f}", "Entry": _px, "Exit": _px, "SL": _px,
                                       "Target": _px, "Gross": _money, "Charges": _money, "Net P&L": _money},
                                      na_rep="-")
    SV._dataframe(sty, height=min(38 * len(df) + 40, 460))


def render(s, status="stopped", running=False, today=None, show_board=True):
    """The Live tab. s = the collector's latest state (or None)."""
    import history_view
    history_view.inject_css()
    st.markdown(SV.CSS, unsafe_allow_html=True)
    day = (s or {}).get("session_date") or (str((s or {}).get("time_ist", ""))[:10] or None)
    src = str((s or {}).get("source") or "")
    tag = " · Simulator" if "SIM" in src.upper() else ""
    st.markdown(f"<div class='sa-title'>{'Session: ' + long_date(day) if day else 'Session: no data yet'}"
                f"<small>Trades &amp; Claude – Live · Engine A · paper trades{tag}</small></div>",
                unsafe_allow_html=True)
    note = SV.market_note(s, status, today)
    if note:
        st.markdown(f"<div class='sa-closed'>{note}</div>", unsafe_allow_html=True)
    if not s:
        st.info("Press **▶ Start** in the sidebar to see today's session. Past days are in "
                "**Trades & Claude – History**.")
        return
    df = TC.state_trades_df(s)
    k = TC.live_kpis(df)
    kpi_cards(k)

    op, cl = TC.open_only(df), TC.closed_only(df)
    st.markdown(f"<div class='hx-h'>Open trades <span class='sa-muted'>({len(op)})</span></div>",
                unsafe_allow_html=True)
    if len(op):
        open_table(op)
    else:
        st.caption("No open trades right now.")
    st.markdown(f"<div class='hx-h'>Closed trades today <span class='sa-muted'>({len(cl)})</span></div>",
                unsafe_allow_html=True)
    if len(cl):
        closed_table(cl)
    else:
        st.caption("No closed trades yet today.")

    st.markdown("<div class='hx-h'>Cumulative net P&amp;L today <span class='sa-muted'>one point per closed trade · "
                "green win · red loss · hollow blue = incl. open trades</span></div>", unsafe_allow_html=True)
    now = str(s.get("time_ist", ""))[11:19]
    SV._show(TCH.cum_pnl_figure(cl, height=300, unrealised=k["unrealised"] if k["open_positions"] else None,
                                now=now), "tl_cum")

    if show_board:
        import streamlit.components.v1 as components
        st.markdown("<div class='hx-h'>Live board <span class='sa-muted'>session chart · trade timeline · alerts &amp; "
                    "activity · Claude · updates in place every 2.5 s</span></div>", unsafe_allow_html=True)
        components.html(SV.live_html(hide=BOARD_HIDE), height=1100, scrolling=False)
