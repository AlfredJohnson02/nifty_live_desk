"""Trade Triggers History tests (history_store.py, the today-only filter of the Trade Triggers tab).
  * A synthetic journal over 3 days (0 trades / wins and losses with square-offs / shadow trades) is archived per
    day; summary numbers equal the sums of the trades; win % / loss % are right; square-offs count by net result.
  * The Trade Triggers tab's data function returns only today's rows; after a date change it returns nothing.
  * Day and full-history Excel files open with openpyxl with the expected sheets, rows and rupee totals.
  * The archive builder is idempotent; a late journal event rebuilds that day; Live and Simulator never mix.
  * A full Simulator day: after the 15:20 square-off the day is in History with the right numbers; downloads work.
Run:  python -m pytest tests/test_history.py -q"""
import io
import json
import os
import sys
import tempfile
from datetime import date, datetime, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import openpyxl

import history_store as HS

NOW = datetime(2026, 12, 4, 10, 0)            # all three synthetic days are finished


def sig(day, hhmm, strat, side="CE", status="EXITED", net=None, gross=None, charges=None, cap=50000.0,
        reason=None, shadow=False, skip=None, exit_hhmm=None, origin="LIVE"):
    created = f"{day}T{hhmm}:00"
    r = {"id": f"{day.replace('-', '')}-{hhmm.replace(':', '')}-{strat.split()[0]}", "strategy": strat,
         "direction": "LONG" if side == "CE" else "SHORT", "created": created, "status": status, "shadow": shadow,
         "score": 70, "option": f"NIFTY 26000 {side}", "strike": 26000, "opt_entry": 150.0, "fill_entry": 150.0,
         "opt_sl": 135.0, "opt_t1": 180.0, "lots": 5 if cap else None, "qty": 325 if cap else None,
         "capital_used": cap if status != "SKIPPED" or shadow else None, "origin": origin,
         "skip_reason": skip, "exit_reason": reason if reason else (skip if status == "SKIPPED" else None),
         "confluence": [], "day_type": "NORMAL", "session": "LIVE"}
    if net is not None:
        r.update({"net_pnl": net, "gross_pnl": gross if gross is not None else net + (charges or 0),
                  "charges": charges or 0.0, "exit_time": f"{day}T{exit_hhmm or '11:00'}:00",
                  "fill_exit": 160.0, "exit_premium": 160.0, "r_multiple": net / 4875.0,
                  "return_on_capital": net / cap if cap else None, "result_points": net / 100})
    return r


def write(path, records, event="EXIT"):
    with open(path, "a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps({"event": "SIGNAL", **{k: v for k, v in r.items()
                                                      if k not in ("net_pnl", "exit_time", "exit_reason")}}) + "\n")
            f.write(json.dumps({"event": event if r.get("exit_time") or r["status"] != "SKIPPED" else "SKIPPED",
                                **r}) + "\n")


DAY_A, DAY_B, DAY_C = "2026-12-01", "2026-12-02", "2026-12-03"


def journal_3_days(d, name="trade_triggers.jsonl"):
    path = os.path.join(d, name)
    write(path, [sig(DAY_A, "15:05", "S1 ORB breakout", status="SKIPPED", skip="after 15:00 cut-off", cap=None),
                 sig(DAY_A, "15:10", "S5 VWAP reclaim/loss", status="SKIPPED", skip="after 15:00 cut-off", cap=None)])
    write(path, [sig(DAY_B, "09:35", "S1 ORB breakout", net=2000.0, charges=100.0, reason="TARGET 1:2",
                     exit_hhmm="10:00"),
                 sig(DAY_B, "09:40", "S4 VWAP pullback", side="PE", net=-1000.0, charges=90.0, reason="STOP LOSS",
                     exit_hhmm="09:50", cap=46800.0),
                 sig(DAY_B, "10:00", "S5 VWAP reclaim/loss", net=300.0, charges=80.0, reason="SQUARE-OFF 15:20",
                     exit_hhmm="15:20", origin="REPLAY"),
                 sig(DAY_B, "11:00", "S5 VWAP reclaim/loss", side="PE", net=-200.0, charges=80.0,
                     reason="SQUARE-OFF 15:20", exit_hhmm="15:20")])
    write(path, [sig(DAY_C, "10:00", "S7 OI wall break", net=1500.0, charges=95.0, reason="TARGET 1:2"),
                 sig(DAY_C, "10:00", "S10 Squeeze breakout", side="PE", net=-700.0, charges=85.0,
                     reason="STOP LOSS"),
                 sig(DAY_C, "10:00", "S11 IB breakout", status="SKIPPED", shadow=True,
                     skip="daily limit: 10 trades", net=500.0, charges=90.0, reason="TARGET 1:2")])
    with open(path, "a", encoding="utf-8") as f:              # a user note: belongs to its signal's day
        f.write(json.dumps({"event": "USER_TAKEN", "id": "20261202-0935-S1", "noted_at": "2026-12-04T09:00:00"}) + "\n")
    return path


def test_archives_and_numbers():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    built = HS.ensure_archives(d, "LIVE", now=NOW)
    assert built == [DAY_A, DAY_B, DAY_C]
    for day in built:
        for fn in ("trades.csv", "signals.csv", "shadow.csv", "summary.json", "journal.jsonl", "signals.jsonl"):
            assert os.path.exists(os.path.join(d, "history", day, fn)), (day, fn)
    a = HS.load_summary(d, "LIVE", DAY_A)
    assert a["trades"] == 0 and a["signals"] == 2 and a["net"] == 0 and "no trades" in a["text"]
    b = HS.load_summary(d, "LIVE", DAY_B)
    trades = HS.load_rows(d, "LIVE", DAY_B, "trades.csv")
    assert len(trades) == b["trades"] == 4
    assert b["net"] == round(sum(t["net_pnl"] for t in trades), 2) == 1100.0
    assert b["charges"] == 350.0 and b["gross"] == 1450.0
    assert b["capital_deployed"] == 50000 * 3 + 46800
    assert (b["wins"], b["losses"], b["square_offs"]) == (2, 2, 2), "square-offs count by their net result"
    assert b["exits_by_reason"] == {"TARGET": 1, "STOP": 1, "SQUARE-OFF": 2, "OTHER": 0}
    assert (b["win_pct"], b["loss_pct"]) == (50.0, 50.0)
    assert b["best_trade"] == {"strategy": "S1 ORB breakout", "net_pnl": 2000.0}
    assert b["worst_trade"]["net_pnl"] == -1000.0
    assert b["peak_capital"] == 100000.0   # 09:40: 96,800; 10:00 exit before entry; 11:00-15:20: two trades open
    assert b["text"].startswith("Wed 02 Dec 2026: 4 trades (2 CE, 2 PE). 1 target, 1 stop, 2 square-offs.")
    assert "Net P&L +Rs 1,100 after Rs 350 charges" in b["text"]
    c = HS.load_summary(d, "LIVE", DAY_C)
    assert c["trades"] == 2 and c["shadow_trades"] == 1 and c["shadow_net"] == 500.0 and c["net"] == 800.0
    assert len(HS.load_rows(d, "LIVE", DAY_C, "shadow.csv")) == 1
    assert len(HS.load_rows(d, "LIVE", DAY_C, "signals.csv")) == 3
    # the user note sits in its signal's day, not on the day it was written
    assert any("USER_TAKEN" in json.dumps(r) for r in HS.load_journal_day(d, "LIVE", DAY_B))
    # all-days table + filters
    data = HS.load_all(d, "LIVE")
    summ = HS.daily_rows(data["days"], data["trades"], data["shadows"])
    assert [s["date"] for s in summ] == [DAY_C, DAY_B, DAY_A], "newest first, 0-trade day included"
    tot = HS.totals(summ)
    assert tot["trades"] == 6 and tot["net"] == 1900.0 and tot["win_pct"] == 50.0
    assert tot["avg_net_per_day"] == round(1900 / 3, 2)
    pe = HS.apply_filters(data["trades"], sides=["PE"])
    assert len(pe) == 3 and all(t["side"] == "PE" for t in pe)
    rep = HS.apply_filters(data["trades"], origins=["REPLAY"])
    assert len(rep) == 1 and rep[0]["strategy"] == "S5 VWAP reclaim/loss"
    only_b = HS.daily_rows(data["days"], data["trades"], data["shadows"], DAY_B, DAY_B)
    assert len(only_b) == 1 and only_b[0]["net"] == 1100.0
    ss = HS.since_start(summ, data["trades"])
    assert ss["best"]["date"] == DAY_B and ss["worst"]["date"] == DAY_C and ss["max_drawdown"] == 0.0


def test_idempotent_and_late_event_rebuilds():
    d = tempfile.mkdtemp()
    path = journal_3_days(d)
    HS.ensure_archives(d, "LIVE", now=NOW)
    before = open(os.path.join(d, "history", DAY_B, "trades.csv"), encoding="utf-8").read()
    assert HS.ensure_archives(d, "LIVE", now=NOW) == [], "nothing changed: nothing rebuilt"
    assert open(os.path.join(d, "history", DAY_B, "trades.csv"), encoding="utf-8").read() == before
    write(path, [sig(DAY_B, "12:00", "S2 ORB retest", net=900.0, charges=70.0, reason="TARGET 1:2",
                     origin="REPLAY")])                         # a later catch-up added a trade to day B
    assert HS.ensure_archives(d, "LIVE", now=NOW) == [DAY_B]
    b = HS.load_summary(d, "LIVE", DAY_B)
    assert b["trades"] == 5 and b["net"] == 2000.0
    rows = HS.load_rows(d, "LIVE", DAY_B, "trades.csv")
    assert len(rows) == len({r["id"] for r in rows}) == 5, "no duplicate rows"


def test_today_unfinished_day_not_archived_until_close():
    d = tempfile.mkdtemp()
    write(os.path.join(d, "trade_triggers.jsonl"),
          [sig("2026-12-04", "09:35", "S1 ORB breakout", status="ACTIVE")])
    assert HS.ensure_archives(d, "LIVE", now=datetime(2026, 12, 4, 12, 0)) == []
    assert HS.ensure_archives(d, "LIVE", now=datetime(2026, 12, 4, 15, 31)) == ["2026-12-04"]


def test_session_folder_day_without_journal_gets_a_zero_row():
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "session", "2026-11-30"))
    assert HS.ensure_archives(d, "LIVE", now=NOW) == ["2026-11-30"]
    assert HS.load_summary(d, "LIVE", "2026-11-30")["trades"] == 0


def test_excel_files():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    HS.ensure_archives(d, "LIVE", now=NOW)
    b = HS.load_summary(d, "LIVE", DAY_B)
    wb = openpyxl.load_workbook(io.BytesIO(HS.day_excel(d, "LIVE", DAY_B)))
    assert wb.sheetnames == ["Summary", "Trades", "Per strategy", "All signals", "Shadow trades", "Raw journal"]
    tr = wb["Trades"]
    assert tr.max_row == 1 + 4 and tr.freeze_panes == "B2" and tr.auto_filter.ref
    assert tr.cell(1, 1).font.bold
    head = [c.value for c in tr[1]]
    net_col = head.index("Net P&L") + 1
    assert round(sum(tr.cell(i, net_col).value for i in range(2, tr.max_row + 1)), 2) == b["net"]
    assert "₹" in tr.cell(2, net_col).number_format
    assert tr.cell(2, net_col).fill.fgColor.rgb.endswith("C6EFCE")          # +2000: green
    summ = {r[0].value: r[1].value for r in wb["Summary"].iter_rows(min_row=2)}
    assert summ["Net P&L"] == b["net"] and summ["Trades"] == 4 and summ["Exits: SQUARE-OFF"] == 2
    assert wb["Raw journal"].max_row == 1 + len(HS.load_journal_day(d, "LIVE", DAY_B))
    assert wb["All signals"].max_row == 1 + 4

    data = HS.load_all(d, "LIVE")
    summ_rows = HS.daily_rows(data["days"], data["trades"], data["shadows"])
    wb = openpyxl.load_workbook(io.BytesIO(HS.history_excel(summ_rows, data["trades"], data["shadows"],
                                                            data["signals"])))
    assert wb.sheetnames == ["Daily summary", "All trades", "All signals", "Per strategy", "Per strategy by day",
                             "Equity curve", "Shadow trades"]
    ds = wb["Daily summary"]
    assert ds.max_row == 1 + 3 + 1, "3 days + totals"
    head = [c.value for c in ds[1]]
    assert ds.cell(ds.max_row, head.index("Net P&L") + 1).value == 1900.0
    assert wb["All trades"].max_row == 1 + 6 and wb["Shadow trades"].max_row == 1 + 1
    assert wb["Equity curve"].max_row == 1 + 3
    eq = list(wb["Equity curve"].iter_rows(min_row=2, values_only=True))
    assert eq[-1][2] == 1900.0
    names = HS.file_names("SIM", day=DAY_B, start=DAY_A, end=DAY_C)
    assert names["day"] == "Nifty_triggers_2026-12-02_SIM.xlsx"
    assert names["history"] == "Nifty_triggers_history_2026-12-01to2026-12-03_SIM.xlsx"


def test_live_and_simulator_never_mix_and_zip_has_no_token():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    write(os.path.join(d, "trade_triggers_SIM.jsonl"),
          [sig(DAY_B, "09:35", "S9 Absorption", net=-4321.0, charges=50.0, reason="STOP LOSS")])
    open(os.path.join(d, ".upstox_token"), "w").write("secret")
    os.makedirs(os.path.join(d, "session", DAY_B))
    open(os.path.join(d, "session", DAY_B, ".upstox_token"), "w").write("secret")
    HS.ensure_archives(d, "LIVE", now=NOW)
    HS.ensure_archives(d, "SIM", now=NOW)
    live, sim = HS.load_all(d, "LIVE"), HS.load_all(d, "SIM")
    assert not any(t["strategy"] == "S9 Absorption" for t in live["trades"])
    assert [t["strategy"] for t in sim["trades"]] == ["S9 Absorption"] and len(sim["days"]) == 1
    assert os.path.isdir(os.path.join(d, "history_SIM", DAY_B))
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(HS.raw_zip(d, "LIVE")))
    names = z.namelist()
    assert not any("upstox_token" in n for n in names)
    assert any(n.endswith("trade_triggers.jsonl") for n in names) and not any("_SIM" in n for n in names)
    assert any("/history/" in n.replace("\\", "/") for n in names)
    zs = zipfile.ZipFile(io.BytesIO(HS.raw_zip(d, "SIM"))).namelist()
    assert any(n.endswith("trade_triggers_SIM.jsonl") for n in zs) and not any(n.endswith("trade_triggers.jsonl")
                                                                               for n in zs)


def test_trade_triggers_tab_is_today_only():
    import triggers_view as TV
    tr = {"day": DAY_C, "signals": [{"id": "a", "created": f"{DAY_C}T10:00:00"},
                                    {"id": "old", "created": f"{DAY_B}T10:00:00"}],
          "open_trades": [{"id": "a", "created": f"{DAY_C}T10:00:00"}], "active": None}
    out = TV.today_only(tr, date(2026, 12, 3))
    assert [g["id"] for g in out["signals"]] == ["a"] and len(out["open_trades"]) == 1
    assert TV.today_only(tr, date(2026, 12, 4)) is None, "a new trading day starts empty"
    assert TV.today_only(None, date(2026, 12, 4)) is None


def test_full_simulator_day_lands_in_history():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import paper_results as PR
    import test_paper_trading as P
    d = tempfile.mkdtemp()
    b = P._replay(P._minutes(), P._bridge(os.path.join(d, "trade_triggers_SIM.jsonl")))
    day = str(P.DAY)
    assert HS.list_days(d, "SIM") == [day], "archived after the simulated 15:20 square-off"
    assert HS.list_days(d, "LIVE") == []
    s = HS.load_summary(d, "SIM", day)
    rep = PR.day_report([g.to_json() for g in b.engine.signals], b.engine.cfg)
    assert s["trades"] == rep["trades"] and abs(s["net"] - rep["net"]) < 0.01
    assert abs(s["charges"] - rep["charges"]) < 0.01 and abs(s["capital_deployed"] - rep["capital_used"]) < 0.01
    wb = openpyxl.load_workbook(io.BytesIO(HS.day_excel(d, "SIM", day)))
    assert wb["Trades"].max_row == 1 + s["trades"]
    data = HS.load_all(d, "SIM")
    wb = openpyxl.load_workbook(io.BytesIO(HS.history_excel(
        HS.daily_rows(data["days"], data["trades"], data["shadows"]), data["trades"], data["shadows"],
        data["signals"])))
    assert wb["Daily summary"].max_row == 3
    print(s["text"])


# ------------------------------------------------------------------------------------------------ the two tabs (UI)
_APP = """
import os, sys
sys.path.insert(0, {repo!r})
import streamlit as st
import history_view
history_view.inject_css()
history_view.render({data!r}, sim_running={sim!r})
"""


def _history_app(data_dir, sim=False):
    from streamlit.testing.v1 import AppTest
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_APP.format(repo=repo, data=data_dir, sim=sim))
    return AppTest.from_file(script, default_timeout=90).run()


def test_history_tab_live_only_no_toggle_no_trade_cards():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    write(os.path.join(d, "trade_triggers_SIM.jsonl"),
          [sig(DAY_B, "09:35", "S9 Absorption", net=-4321.0, charges=50.0, reason="STOP LOSS")])
    HS.ensure_archives(d, "SIM", now=NOW)                    # simulator archive exists on disk...
    at = _history_app(d, sim=True)
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.radio) == 0, "no Live / Simulator toggle"
    page = " ".join(m.value for m in at.markdown)
    assert "S9 Absorption" not in page, "...but is never shown"
    assert "Simulator running: these tabs show live data only." in page
    assert "Trade Triggers History" in page and "ALL DAYS" in page and "DAY DETAIL" in page and "SINCE 01 DEC 2026" in page   # "Since <first day>"
    heads = [b.label for b in at.button if b.key and b.key.startswith("hxc_")]      # collapsible block headers
    assert [h.split(" :gray")[0] for h in heads] == [
        "▾ All days (3)", "▾ Day summary", "▾ Trades (2)", "▾ Per strategy", "▾ Intraday P&L charts",
        "▾ All signals (3)", "▾ Shadow trades (1)", "▾ Daily net P&L", "▾ Equity curve and drawdown",
        "▾ Per-strategy totals", "▾ Per strategy by day"], heads
    assert len(at.expander) == 0
    assert not any("Option" in m.value and "Entry      :" in m.value for m in at.code), "no trade cards"
    assert os.path.isdir(os.path.join(d, "history_SIM", DAY_B)), "simulator archive left untouched"
    # both Excel downloads: the selected day and the (filtered) full history
    dls = {b.proto.label: b for b in at.get("download_button")}
    assert "⬇ Download all data (Excel)" in dls and "⬇ Download this day (Excel)" in dls


def test_trade_triggers_tab_shows_live_journal_while_simulator_runs():
    import triggers_view as TV
    d = tempfile.mkdtemp()
    today = "2026-12-04"
    write(os.path.join(d, "trade_triggers.jsonl"),
          [sig(today, "10:00", "S1 ORB breakout", net=1200.0, charges=90.0, reason="TARGET 1:2"),
           sig(DAY_B, "10:00", "S4 VWAP pullback", net=-500.0, reason="STOP LOSS")])
    write(os.path.join(d, "trade_triggers_SIM.jsonl"),
          [sig(today, "10:05", "S9 Absorption", net=-4321.0, reason="STOP LOSS")])
    assert TV.is_simulator({"triggers": {"session": "SIM-11"}}) and not TV.is_simulator({"triggers": {"session": "LIVE"}})
    tr = TV.live_today_from_journal(os.path.join(d, "trade_triggers.jsonl"), today)
    assert [g["strategy"] for g in tr["signals"]] == ["S1 ORB breakout"], "today's LIVE rows only"
    assert tr["report_today"]["net"] == 1200.0 and "card" in tr["signals"][0]
