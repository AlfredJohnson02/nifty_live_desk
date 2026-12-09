"""Shared, pure data functions for the trade tabs ("Trades & Claude – Live" / "– History", and "Trade Triggers History"
through trigger_trades.py, which maps the trigger trades to these same columns).

  load_real_trades(start, end)   REAL MARKET trades only (data/strategy_journal.jsonl and its archives in
                                 data/strategy_history/). Simulator files are never opened, and any row from a
                                 simulator / backtest session is dropped here, at load time.
  state_trades_df(s)             today's trades from the live state (Live tab), in the same columns
  compute_kpis(df)               KPI numbers over CLOSED trades (both tabs use this one function)
  daily_pnl(df)                  one row per trading day, with the cumulative net
  to_excel(df, start, end)       Trades / Daily Summary / Summary workbook as bytes (openpyxl)
  group_stats(df, col)           per-group results (the Trade Triggers History tab: P&L and win rate per trigger)

Win = net P&L > 0, loss = net P&L < 0 (after charges), as in strategy_history.py. No Streamlit here.
"""
import io
import math
import os
from typing import Optional

import pandas as pd

import paths as P
import strategy_history as SH

COLS = ["date", "id", "session", "origin", "opened", "closed", "option", "strike", "side", "lots", "qty", "entry",
        "exit_price", "sl", "initial_sl", "target", "exit_reason", "gross", "charges", "net", "r_multiple",
        "capital_used", "ltp"]
NUM_COLS = ["strike", "lots", "qty", "entry", "exit_price", "sl", "initial_sl", "target", "gross", "charges", "net",
            "r_multiple", "capital_used", "ltp"]
SIM_MARKERS = ("SIM", "BACKTEST", "BT")       # session ids / origins that are never real-market trades


# --------------------------------------------------------------------------------------------- frames
def to_frame(rows) -> pd.DataFrame:
    """Rows (dicts) -> a DataFrame with COLS, numbers as floats, sorted by date and entry time."""
    df = pd.DataFrame(list(rows or []))
    for c in COLS:
        if c not in df.columns:
            df[c] = None
    df = df[COLS + [c for c in df.columns if c not in COLS]].copy()
    for c in NUM_COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in ("date", "opened", "closed", "session", "origin", "option", "side", "exit_reason", "id"):
        df[c] = df[c].where(df[c].notna(), None)
    if len(df):
        df = df.sort_values(["date", "opened"], key=lambda s: s.astype(str), kind="stable").reset_index(drop=True)
    return df


def is_sim(session=None, origin=None, source=None) -> bool:
    """True for a simulator / backtest row (session "SIM-11", origin "SIM", source "SIM", ...)."""
    for v in (session, origin, source):
        s = str(v or "").strip().upper()
        if s and any(s == m or s.startswith(m + "-") or s.startswith(m + "_") for m in SIM_MARKERS):
            return True
    return False


def exclude_sim(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not len(df):
        return to_frame([])
    src = df["source"] if "source" in df.columns else pd.Series([None] * len(df), index=df.index)
    keep = [not is_sim(a, b, c) for a, b, c in zip(df["session"], df["origin"], src)]
    return df[keep].reset_index(drop=True)


def closed_only(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not len(df):
        return to_frame([])
    return df[df["exit_price"].notna() & df["closed"].notna()].reset_index(drop=True)


def open_only(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not len(df):
        return to_frame([])
    return df[df["exit_price"].isna() | df["closed"].isna()].reset_index(drop=True)


# --------------------------------------------------------------------------------------------- loading
def load_real_trades(start=None, end=None, data_dir: Optional[str] = None) -> pd.DataFrame:
    """Every REAL MARKET trade between start and end ("YYYY-MM-DD", inclusive; None = open end).

    Reads only the LIVE (Upstox) archives and, for days not archived yet (today before 15:30), the LIVE journal.
    The simulator's journal / archives are never read; rows from a SIM / backtest session are dropped as well."""
    data_dir = data_dir or P.DATA_DIR
    start, end = (str(start) if start else None), (str(end) if end else None)
    inside = lambda d: not ((start and d < start) or (end and d > end))
    rows, archived = [], set(SH.list_days(data_dir, "LIVE"))
    for d in archived:
        if inside(d):
            try:
                rows += SH.load_trades(data_dir, "LIVE", d)
            except Exception as e:
                print(f"[trades] could not read archive {d}: {e}")
    try:
        by_day = SH.read_events(SH.paths(data_dir, "LIVE")["journal"])
    except Exception as e:
        print(f"[trades] could not read the journal: {e}")
        by_day = {}
    for d, ev in by_day.items():
        if d not in archived and inside(d):
            rows += [SH.trade_row(r) for r in SH.final_trades(ev)]
    return exclude_sim(to_frame(rows))


def data_mtime(data_dir: Optional[str] = None) -> float:
    """Changes when the LIVE journal or an archive changes: a cache key for the page."""
    data_dir = data_dir or P.DATA_DIR
    try:
        j = os.path.getmtime(SH.paths(data_dir, "LIVE")["journal"])
    except OSError:
        j = 0.0
    return j + SH.history_mtime(data_dir, "LIVE")


def state_trades_df(s: Optional[dict]) -> pd.DataFrame:
    """Today's Engine A trades from the collector's live state (open and closed), in COLS."""
    if not s:
        return to_frame([])
    day = s.get("session_date") or str(s.get("time_ist", ""))[:10]
    trades = list(s.get("trades") or [])
    op = s.get("open_trade")
    if op and not any(t.get("id") == op.get("id") for t in trades):
        trades.append(op)
    rows = []
    for t in trades:
        closed = t.get("exit") is not None
        rows.append({"date": day, "id": t.get("id"), "session": "SIM" if "SIM" in str(s.get("source", "")).upper()
                     else "LIVE", "origin": t.get("origin") or "LIVE", "opened": t.get("opened_s") or t.get("opened"),
                     "closed": t.get("closed") if closed else None, "option": t.get("symbol"),
                     "strike": t.get("strike"), "side": t.get("side"), "lots": t.get("lots"), "qty": t.get("qty"),
                     "entry": t.get("entry"), "exit_price": t.get("exit"), "sl": t.get("sl"),
                     "initial_sl": t.get("initial_sl"), "target": t.get("target"),
                     "exit_reason": t.get("status") if closed else "OPEN", "gross": t.get("gross"),
                     "charges": t.get("charges"), "net": t.get("net"), "r_multiple": t.get("r_multiple"),
                     "capital_used": t.get("capital_used"), "ltp": t.get("price_now")})
    return to_frame(rows)


# --------------------------------------------------------------------------------------------- numbers
def _f(x) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _ordered(df: pd.DataFrame) -> pd.DataFrame:
    """Closed trades in the order they were closed."""
    c = closed_only(df)
    if not len(c):
        return c
    key = c["date"].astype(str) + " " + c["closed"].astype(str).str.slice(0, 8)
    return c.assign(_k=key).sort_values("_k", kind="stable").drop(columns="_k").reset_index(drop=True)


def daily_pnl(df: pd.DataFrame) -> pd.DataFrame:
    """One row per trading day (closed trades): date, trades, wins, losses, gross, charges, net, capital, cum_net."""
    cols = ["date", "trades", "wins", "losses", "gross", "charges", "net", "capital", "cum_net"]
    c = closed_only(df)
    if not len(c):
        return pd.DataFrame(columns=cols)
    g = c.assign(win=(c["net"].fillna(0) > 0).astype(int), loss=(c["net"].fillna(0) < 0).astype(int)) \
         .groupby("date", sort=True)
    out = pd.DataFrame({"trades": g.size(), "wins": g["win"].sum(), "losses": g["loss"].sum(),
                        "gross": g["gross"].sum(min_count=1).fillna(0).round(2),
                        "charges": g["charges"].sum(min_count=1).fillna(0).round(2),
                        "net": g["net"].sum(min_count=1).fillna(0).round(2),
                        "capital": g["capital_used"].sum(min_count=1).fillna(0).round(2)}).reset_index()
    out["cum_net"] = out["net"].cumsum().round(2)
    return out[cols]


def compute_kpis(df: pd.DataFrame) -> dict:
    """KPI numbers over the CLOSED trades of df. Safe on an empty frame (counts 0, the rest None)."""
    c = _ordered(df)
    n = len(c)
    nets = c["net"].fillna(0.0) if n else pd.Series(dtype=float)
    wins, losses = nets[nets > 0], nets[nets < 0]
    gw, gl = float(wins.sum()), float(-losses.sum())
    cum = nets.cumsum()
    dd = (cum - cum.cummax().clip(lower=0)) if n else pd.Series(dtype=float)
    daily = daily_pnl(c)
    best_day = daily.loc[daily["net"].idxmax()] if len(daily) else None
    worst_day = daily.loc[daily["net"].idxmin()] if len(daily) else None
    cap = c["capital_used"].dropna() if n else pd.Series(dtype=float)
    pick = lambda i: {"option": c.loc[i, "option"], "date": c.loc[i, "date"], "net": round(float(nets[i]), 2)}
    charges = c["charges"].dropna() if n else pd.Series(dtype=float)
    return {
        "trades": n, "wins": int(len(wins)), "losses": int(len(losses)),
        "win_rate": round(100 * len(wins) / n, 1) if n else None,
        "net": round(float(nets.sum()), 2) if n else 0.0,
        "gross": round(float(c["gross"].fillna(0).sum()), 2) if n else 0.0,
        "charges": round(float(charges.sum()), 2) if len(charges) else None,
        "avg_win": round(gw / len(wins), 2) if len(wins) else None,
        "avg_loss": round(-gl / len(losses), 2) if len(losses) else None,
        "profit_factor": round(gw / gl, 2) if gl > 0 else (math.inf if gw > 0 else None),
        "max_drawdown": round(float(dd.min()), 2) if n else 0.0,
        "best_day": {"date": best_day["date"], "net": float(best_day["net"])} if best_day is not None else None,
        "worst_day": {"date": worst_day["date"], "net": float(worst_day["net"])} if worst_day is not None else None,
        "avg_capital": round(float(cap.mean()), 2) if len(cap) else None,
        "trading_days": int(len(daily)),
        "best_trade": pick(nets.idxmax()) if n else None,
        "worst_trade": pick(nets.idxmin()) if n else None,
    }


def live_kpis(df: pd.DataFrame) -> dict:
    """compute_kpis plus the live extras for today: unrealised, total net, capital now / peak, open positions."""
    k = compute_kpis(df)
    op = open_only(df)
    unreal = round(float(op["net"].fillna(0).sum()), 2) if len(op) else 0.0
    rows = df.to_dict("records") if len(df) else []
    for r in rows:                                   # SH.peak_capital wants None, not NaN, for "still open"
        r["closed"] = r["closed"] if isinstance(r.get("closed"), str) else None
    k.update({"realised": k["net"], "unrealised": unreal, "net_total": round(k["net"] + unreal, 2),
              "open_positions": int(len(op)),
              "capital_now": round(float(op["capital_used"].fillna(0).sum()), 2) if len(op) else 0.0,
              "capital_peak": SH.peak_capital(rows)})
    return k


# --------------------------------------------------------------------------------------------- Excel
TRADE_SHEET = [("date", "Date"), ("opened", "Entry time"), ("closed", "Exit time"), ("option", "Symbol"),
               ("strike", "Strike"), ("side", "CE/PE"), ("qty", "Qty"), ("entry", "Entry price"),
               ("exit_price", "Exit price"), ("sl", "SL"), ("target", "Target"), ("exit_reason", "Exit reason"),
               ("gross", "Gross P&L"), ("charges", "Charges"), ("net", "P&L"), ("capital_used", "Capital used"),
               ("origin", "Origin")]
PNL_HEADERS = {"P&L", "Gross P&L", "Net P&L", "Cumulative P&L"}


def excel_name(start, end, prefix: str = "nifty_trades") -> str:
    start, end = str(start or "all"), str(end or start or "all")
    return f"{prefix}_{start}.xlsx" if start == end else f"{prefix}_{start}_to_{end}.xlsx"


def kpi_rows(k: dict, start=None, end=None):
    pf = k["profit_factor"]
    return [("From", str(start or "")), ("To", str(end or start or "")), ("Net P&L", k["net"]),
            ("Gross P&L", k["gross"]), ("Charges", k["charges"]), ("Trades", k["trades"]), ("Wins", k["wins"]),
            ("Losses", k["losses"]), ("Win rate %", k["win_rate"]), ("Average win", k["avg_win"]),
            ("Average loss", k["avg_loss"]),
            ("Profit factor", "no losses" if pf == math.inf else pf), ("Max drawdown", k["max_drawdown"]),
            ("Best day", f"{k['best_day']['date']} ({k['best_day']['net']:+,.2f})" if k["best_day"] else None),
            ("Worst day", f"{k['worst_day']['date']} ({k['worst_day']['net']:+,.2f})" if k["worst_day"] else None),
            ("Average capital per trade", k["avg_capital"]), ("Trading days", k["trading_days"])]


def _format_sheet(ws, pnl_cols=(), pnl_rows=()):
    """Bold header, frozen top row, auto column widths, P&L cells green / red."""
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    green, red = Font(color="FF15803D", bold=True), Font(color="FFB91C1C", bold=True)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for idx, col in enumerate(ws.iter_cols(min_row=1, max_row=ws.max_row), start=1):
        width = max((len(str(c.value)) for c in col if c.value is not None), default=6)
        ws.column_dimensions[get_column_letter(idx)].width = min(max(8, width + 2), 60)
        if col[0].value in pnl_cols:
            for c in col[1:]:
                if isinstance(c.value, (int, float)) and c.value:
                    c.font = green if c.value > 0 else red
                    c.number_format = "#,##0.00"
    for r in pnl_rows:                                   # Summary sheet: the value next to a P&L label
        for row in ws.iter_rows(min_row=2):
            if row[0].value == r and isinstance(row[1].value, (int, float)) and row[1].value:
                row[1].font = green if row[1].value > 0 else red


def group_stats(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """Closed trades per value of `col` (e.g. the trigger that fired): trades, wins, losses, win rate %, net, average
    net. Sorted by net, best first. Empty frame -> no rows."""
    cols = [col, "trades", "wins", "losses", "win_rate", "net", "avg_net"]
    c = closed_only(df)
    if not len(c) or col not in c.columns:
        return pd.DataFrame(columns=cols)
    nets = c["net"].fillna(0.0)
    g = c.assign(_n=nets, win=(nets > 0).astype(int), loss=(nets < 0).astype(int),
                 **{col: c[col].fillna("(none)")}).groupby(col, sort=False)
    out = pd.DataFrame({"trades": g.size(), "wins": g["win"].sum(), "losses": g["loss"].sum(),
                        "net": g["_n"].sum().round(2)}).reset_index()
    out["win_rate"] = (100 * out["wins"] / out["trades"]).round(1)
    out["avg_net"] = (out["net"] / out["trades"]).round(2)
    return out.sort_values(["net", col], ascending=[False, True], kind="stable").reset_index(drop=True)[cols]


def group_detail(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """group_stats plus average win / average loss over the closed trades, and the capital used by ALL of the group's
    trades (open ones included). Groups with only open trades are listed with 0 closed trades."""
    cols = [col, "trades", "wins", "losses", "win_rate", "net", "avg_net", "avg_win", "avg_loss", "capital"]
    if df is None or not len(df) or col not in df.columns:
        return pd.DataFrame(columns=cols)
    out = group_stats(df, col)
    c = closed_only(df)
    if len(c):
        n = c["net"].fillna(0.0)
        key = c[col].fillna("(none)")
        aw = n[n > 0].groupby(key[n > 0]).mean().round(2)
        al = n[n < 0].groupby(key[n < 0]).mean().round(2)
        out["avg_win"] = out[col].map(aw)
        out["avg_loss"] = out[col].map(al)
    else:
        out["avg_win"] = out["avg_loss"] = None
    cap = df.assign(_k=df[col].fillna("(none)")).groupby("_k")["capital_used"].sum(min_count=1).round(2)
    for g in [g for g in cap.index if g not in set(out[col])]:       # groups with open trades only
        out.loc[len(out), [col, "trades", "wins", "losses", "net"]] = [g, 0, 0, 0, 0.0]
    out["capital"] = out[col].map(cap)
    return out[cols].reset_index(drop=True)


def to_excel(df: pd.DataFrame, start=None, end=None, extra_cols=()) -> bytes:
    """The filtered trades as an .xlsx (sheets Trades, Daily Summary, Summary). Works on an empty frame too.
    extra_cols: (column, header) pairs added to the Trades sheet after the standard ones (e.g. the trigger)."""
    c = closed_only(df)
    trades = pd.DataFrame({lab: c[col] if col in c.columns else None for col, lab in list(TRADE_SHEET) + list(extra_cols)})
    if not len(trades):
        trades = pd.DataFrame(columns=[lab for _, lab in list(TRADE_SHEET) + list(extra_cols)])
    d = daily_pnl(c).rename(columns={"date": "Date", "trades": "Trades", "wins": "Wins", "losses": "Losses",
                                     "gross": "Gross P&L", "charges": "Charges", "net": "Net P&L",
                                     "capital": "Capital used", "cum_net": "Cumulative P&L"})
    summ = pd.DataFrame(kpi_rows(compute_kpis(c), start, end), columns=["Item", "Value"])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, frame in (("Trades", trades), ("Daily Summary", d), ("Summary", summ)):
            frame.to_excel(w, sheet_name=name, index=False)
        _format_sheet(w.sheets["Trades"], PNL_HEADERS)
        _format_sheet(w.sheets["Daily Summary"], PNL_HEADERS)
        _format_sheet(w.sheets["Summary"], pnl_rows=("Net P&L", "Gross P&L", "Max drawdown", "Average win",
                                                     "Average loss"))
    return buf.getvalue()
