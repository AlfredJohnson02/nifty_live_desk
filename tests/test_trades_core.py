"""Shared data functions of the two Engine A tabs (trades_core.py) and both tabs through Streamlit's AppTest:
  * load_real_trades reads REAL MARKET trades only: the simulator's journal / archives are never read, and a
    simulator-session row that ends up in the live journal is dropped at load time;
  * compute_kpis / daily_pnl numbers, empty periods, the live extras from a state;
  * the Excel export opens with openpyxl: 3 sheets, bold frozen header, green / red P&L cells;
  * the Live and History tabs render without exceptions (data, and an empty period).
Run:  python -m pytest tests/test_trades_core.py -q"""
import io
import math
import os
import sys
import tempfile
from datetime import date

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import strategy_history as SH  # noqa: E402
import trades_charts as TCH  # noqa: E402
import trades_core as TC  # noqa: E402
from test_strategy_history import NOW, journal_3_days, trade_events, write  # noqa: E402

REAL_NETS = [6400.0, -3350.0, -1725.0, 3150.0, 6400.0]    # journal_3_days (the last one is a REPLAY)


def data_dir():
    """LIVE journal (3 days, archived) + today's unarchived LIVE trade + a stray SIM-session trade in the LIVE
    journal + a full SIM journal and SIM archives."""
    d = tempfile.mkdtemp()
    journal_3_days(d)
    SH.ensure_archives(d, "LIVE", now=NOW)
    write(d, trade_events("2026-12-05", "09:30", 26000, "CE", 130, "TARGET"), mode="a")          # today, real
    write(d, trade_events("2026-12-05", "11:00", 26100, "PE", 50, "STOPPED", session="SIM-11"), mode="a")
    journal_3_days(d, name="strategy_journal_SIM.jsonl", session="SIM-7")
    SH.ensure_archives(d, "SIM", now=NOW)
    return d


def sample_df():
    real = [dict(date="2026-12-01", opened="10:00:00", closed="10:20:00", option="NIFTY 26000 CE", side="CE",
                 strike=26000, entry=100, exit_price=120, net=1000, gross=1100, charges=100, capital_used=30000,
                 session="LIVE", origin="LIVE"),
            dict(date="2026-12-01", opened="11:00:00", closed="11:30:00", option="NIFTY 25900 PE", side="PE",
                 strike=25900, entry=100, exit_price=90, net=-600, gross=-500, charges=100, capital_used=20000,
                 session="LIVE", origin="REPLAY"),
            dict(date="2026-12-02", opened="09:30:00", closed="10:00:00", option="NIFTY 26050 CE", side="CE",
                 strike=26050, entry=80, exit_price=95, net=400, gross=500, charges=100, capital_used=25000,
                 session="LIVE", origin="LIVE")]
    sim = [dict(date="2026-12-01", opened="12:00:00", closed="12:30:00", option="NIFTY 26000 CE", side="CE",
                strike=26000, entry=100, exit_price=200, net=99999, gross=99999, charges=0, capital_used=1,
                session="SIM-11", origin="LIVE"),
           dict(date="2026-12-02", opened="12:00:00", closed="12:30:00", option="X", side="PE", strike=1, entry=1,
                exit_price=1, net=-55555, session="LIVE", origin="BACKTEST"),
           dict(date="2026-12-02", opened="13:00:00", closed="13:30:00", option="Y", side="PE", strike=1, entry=1,
                exit_price=1, net=777, session="LIVE", origin="LIVE", source="SIM")]
    return TC.to_frame(real + sim)


# --------------------------------------------------------------------------------------------- pure functions
def test_sim_rows_are_excluded_from_a_mixed_frame():
    df = TC.exclude_sim(sample_df())
    assert len(df) == 3 and set(df["session"]) == {"LIVE"}
    assert 99999 not in set(df["net"]) and -55555 not in set(df["net"]) and 777 not in set(df["net"])


def test_load_real_trades_reads_live_only_and_drops_sim_sessions():
    d = data_dir()
    df = TC.load_real_trades(data_dir=d)
    assert sorted(df["net"].tolist()) == sorted(REAL_NETS + [9650.0])          # + today's real trade
    assert len(df) == 6                                           # 5 archived + today's unarchived real trade
    assert not df["session"].astype(str).str.upper().str.startswith("SIM").any()
    assert "2026-12-05" in set(df["date"])                        # today, from the journal (not archived yet)
    one = TC.load_real_trades("2026-12-02", "2026-12-02", d)
    assert sorted(one["net"]) == [-1725.0, 3150.0]
    assert len(TC.load_real_trades("2026-11-01", "2026-11-30", d)) == 0


def test_compute_kpis_and_daily():
    df = TC.exclude_sim(sample_df())
    k = TC.compute_kpis(df)
    assert (k["trades"], k["wins"], k["losses"]) == (3, 2, 1)
    assert k["net"] == 800 and k["gross"] == 1100 and k["charges"] == 300
    assert k["win_rate"] == round(200 / 3, 1) and k["avg_win"] == 700 and k["avg_loss"] == -600
    assert k["profit_factor"] == round(1400 / 600, 2)
    assert k["max_drawdown"] == -600                              # 1000 -> 400 (peak 1000)
    assert k["best_day"] == {"date": "2026-12-01", "net": 400.0} or k["best_day"]["net"] == 400.0
    assert k["trading_days"] == 2 and k["avg_capital"] == 25000
    daily = TC.daily_pnl(df)
    assert daily["net"].tolist() == [400.0, 400.0] and daily["cum_net"].tolist() == [400.0, 800.0]
    assert daily["trades"].tolist() == [2, 1] and daily["wins"].tolist() == [1, 1]


def test_empty_period_never_crashes():
    e = TC.to_frame([])
    k = TC.compute_kpis(e)
    assert k["trades"] == 0 and k["win_rate"] is None and k["profit_factor"] is None and k["best_day"] is None
    assert len(TC.daily_pnl(e)) == 0
    assert TC.to_excel(e, "2026-12-01", "2026-12-07")[:2] == b"PK"
    for fig in (TCH.cum_pnl_figure(e), TCH.timeline_figure(e), TCH.daily_bars_figure(TC.daily_pnl(e)),
                TCH.month_calendar_figure(TC.daily_pnl(e), "2026-12")):
        assert fig is not None
    k = TC.compute_kpis(TC.to_frame([dict(date="2026-12-01", opened="10:00", closed="10:30", exit_price=1, net=50)]))
    assert k["profit_factor"] == math.inf


def test_excel_export_opens_and_is_formatted():
    from openpyxl import load_workbook
    df = TC.exclude_sim(sample_df())
    wb = load_workbook(io.BytesIO(TC.to_excel(df, "2026-12-01", "2026-12-02")))
    assert wb.sheetnames == ["Trades", "Daily Summary", "Summary"]
    ws = wb["Trades"]
    head = [c.value for c in ws[1]]
    assert head[:12] == ["Date", "Entry time", "Exit time", "Symbol", "Strike", "CE/PE", "Qty", "Entry price",
                         "Exit price", "SL", "Target", "Exit reason"] and "P&L" in head and "Capital used" in head
    assert ws.max_row == 4 and all(c.font.bold for c in ws[1]) and ws.freeze_panes == "A2"
    pnl = head.index("P&L")
    colours = {ws.cell(r, pnl + 1).value: ws.cell(r, pnl + 1).font.color.rgb for r in range(2, 5)}
    assert colours[1000] == "FF15803D" and colours[-600] == "FFB91C1C"
    assert ws.column_dimensions["D"].width >= len("NIFTY 26000 CE")
    d = wb["Daily Summary"]
    assert [c.value for c in d[1]][:4] == ["Date", "Trades", "Wins", "Losses"] and d.max_row == 3
    s = {r[0].value: r[1].value for r in wb["Summary"].iter_rows(min_row=2)}
    assert s["Net P&L"] == 800 and s["Trades"] == 3 and s["From"] == "2026-12-01"
    assert TC.excel_name("2026-12-01", "2026-12-07") == "nifty_trades_2026-12-01_to_2026-12-07.xlsx"
    assert TC.excel_name("2026-12-04", "2026-12-04") == "nifty_trades_2026-12-04.xlsx"


LIVE_STATE = {"session_date": "2026-12-07", "time_ist": "2026-12-07 13:30:05", "updated_at": "2026-12-07T13:30:05",
              "source": "UPSTOX", "candles": [],
              "trades": [{"id": "a", "symbol": "NIFTY 25650 CE", "side": "CE", "strike": 25650, "opened_s": "10:20:00",
                          "closed": "10:25:00", "entry": 199.8, "sl": 216.0, "initial_sl": 190.0, "target": 240.35,
                          "exit": 203.85, "status": "STOPPED", "price_now": 203.85, "net": 908.0, "gross": 1053.0,
                          "charges": 145.0, "lots": 4, "qty": 260, "capital_used": 51948.0, "origin": "LIVE"},
                         {"id": "b", "symbol": "NIFTY 25600 PE", "side": "PE", "strike": 25600, "opened_s": "12:35:00",
                          "closed": None, "entry": 181.1, "sl": 170.0, "initial_sl": 126.77, "target": 289.76,
                          "exit": None, "status": "OPEN", "price_now": 190.0, "net": 2200.0, "lots": 4, "qty": 260,
                          "capital_used": 47086.0, "origin": "LIVE"}]}


def test_live_kpis_from_state():
    k = TC.live_kpis(TC.state_trades_df(LIVE_STATE))
    assert k["realised"] == 908 and k["unrealised"] == 2200 and k["net_total"] == 3108
    assert k["open_positions"] == 1 and k["capital_now"] == 47086 and k["capital_peak"] == 51948
    assert k["trades"] == 1 and k["wins"] == 1 and k["best_trade"]["net"] == 908


# --------------------------------------------------------------------------------------------- the two tabs
_APP = """
import sys, json
from datetime import date
sys.path.insert(0, {repo!r})
import streamlit as st
import {mod}
{call}
"""


def _run(mod, call):
    from streamlit.testing.v1 import AppTest
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_APP.format(repo=repo, mod=mod, call=call))
    at = AppTest.from_file(script, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _html(at):
    return " ".join(m.value for m in at.markdown)


def test_history_tab_real_only_and_empty_period():
    d = data_dir()
    at = _run("trades_history_view", f"trades_history_view.render({d!r}, today=date(2026, 12, 5))")
    html = _html(at)
    assert "Net P&amp;L" in html or "Net P&L" in html
    assert "+₹20,525" in html                      # LIVE + REPLAY: 6400 - 3350 - 1725 + 3150 + 6400 + today 9650
    assert "99,999" not in html and "Alerts" not in html and "Claude's latest view" not in html
    assert any(b.label == "⬇ Download Excel" for b in at.get("download_button"))
    at.multiselect(key="th_origin").set_value(["LIVE"]).run()
    assert "+₹14,125" in _html(at)                 # without the REPLAY trade (6400)
    at.multiselect(key="th_origin").set_value(["REPLAY"]).run()
    at.multiselect(key="th_side").set_value(["CE"]).run()
    assert any("6 trades hidden by the Origin / CE-PE filters" in x.value for x in at.info)   # the REPLAY one is a PE
    at.multiselect(key="th_origin").set_value(["LIVE", "REPLAY"]).run()
    at.multiselect(key="th_side").set_value(["CE", "PE"]).run()
    at.selectbox(key="th_day").set_value("2026-12-01").run()
    assert not at.exception and "Tuesday, 1 December 2026" in _html(at)
    at.radio(key="th_cal_view").set_value("Daily bars").run()
    assert not at.exception
    e = _run("trades_history_view", f"trades_history_view.render({tempfile.mkdtemp()!r}, today=date(2026, 12, 5))")
    assert any("No trades in this period." in x.value for x in e.info)


def test_live_tab_renders_today():
    import json
    at = _run("trades_live_view", f"trades_live_view.render(json.loads({json.dumps(LIVE_STATE)!r}), status='live', "
                                  f"running=True, show_board=False)")
    html = _html(at)
    assert "Session: Monday, 7 December 2026" in html
    assert "+₹3,108" in html and "+₹908" in html and "+₹2,200" in html
    tables = [t.value for t in at.dataframe]
    assert any("Live P&L" in t.columns and len(t) == 1 for t in tables)
    assert any("Exit time" in t.columns and len(t) == 1 for t in tables)
    e = _run("trades_live_view", "trades_live_view.render(None, status='stopped', show_board=False)")
    assert any("Start" in x.value for x in e.info)
