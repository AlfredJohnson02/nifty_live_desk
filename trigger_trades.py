"""Adapter: Trade Triggers paper trades -> the standard trade columns of trades_core (so the Trade Triggers History tab
can use the same dashboard as Trades & Claude – History). Pure: no Streamlit.

Where Trade Triggers trades live (history_store.py):
    data/trade_triggers.jsonl                 the LIVE (Upstox) journal: one JSON event per signal update
    data/history/<day>/signals.jsonl          the latest engine record per signal of an archived (finished) day
    data/trade_triggers_SIM.jsonl, data/history_SIM/   the simulator's: never opened here

Field mapping (trigger record -> standard column):
    created[:10] -> date          created (HH:MM:SS) -> opened     exit_time (HH:MM:SS) -> closed
    option -> option (symbol)     strike -> strike                 side (or direction LONG/SHORT) -> side (CE/PE)
    fill_entry | opt_entry -> entry                                fill_exit | exit_premium -> exit_price
    opt_sl_now | opt_sl -> sl     opt_sl -> initial_sl             opt_t1 -> target
    gross_pnl / charges / net_pnl -> gross / charges / net         r_multiple | result_r -> r_multiple
    strategy (e.g. "S4 VWAP pullback") -> trigger                  fut_entry / exit_fut -> fut_entry / fut_exit
    lots, qty, capital_used, exit_reason, origin (LIVE / REPLAY), session (LIVE / SIM-<seed>) as they are
Only trades taken (status ACTIVE / T1_HIT / EXITED, not shadow) are rows; skipped signals and shadow trades are not.
Rows from before the rupee test have no net P&L: they show as 0 rupees.
"""
import os
from typing import Optional

import pandas as pd

import history_store as HS
import paths as P
import trades_core as TC

SOURCE = "LIVE"


def _hms(v) -> Optional[str]:
    s = str(v or "")
    return s[11:19] if len(s) >= 19 else (s[11:16] or None)


def _side(r: dict) -> Optional[str]:
    s = str(r.get("side") or "").upper()
    if s in ("CE", "PE"):
        return s
    d = r.get("direction")
    return "CE" if d == "LONG" else "PE" if d == "SHORT" else None


def _first(*vals):
    for v in vals:
        if v is not None:
            return v
    return None


def trigger_row(r: dict) -> dict:
    """One Trade Triggers engine record -> a row in trades_core's columns, plus trigger / score / fut prices."""
    exited = bool(r.get("exit_time"))
    exit_px = _first(r.get("fill_exit"), r.get("exit_premium")) if exited else None
    return {"date": str(r.get("created", ""))[:10], "id": r.get("id"), "session": r.get("session") or "LIVE",
            "origin": r.get("origin") or "LIVE", "source": r.get("source"),
            "opened": _hms(r.get("created")), "closed": _hms(r.get("exit_time")) if exited else None,
            "option": r.get("option"), "strike": r.get("strike"), "side": _side(r), "lots": r.get("lots"),
            "qty": r.get("qty"), "entry": _first(r.get("fill_entry"), r.get("opt_entry")), "exit_price": exit_px,
            "sl": _first(r.get("opt_sl_now"), r.get("opt_sl")), "initial_sl": r.get("opt_sl"),
            "target": r.get("opt_t1"), "exit_reason": r.get("exit_reason") if exited else "OPEN",
            "gross": r.get("gross_pnl"), "charges": r.get("charges"), "net": r.get("net_pnl"),
            "r_multiple": _first(r.get("r_multiple"), r.get("result_r")), "capital_used": r.get("capital_used"),
            "ltp": None, "trigger": r.get("strategy"), "score": r.get("score"),
            "fut_entry": r.get("fut_entry"), "fut_exit": r.get("exit_fut") if exited else None}


def to_frame(records) -> pd.DataFrame:
    """Engine records -> standard frame of the TRADES among them (skipped signals and shadows dropped)."""
    df = TC.to_frame([trigger_row(r) for r in records or [] if HS.is_trade(r)])
    for c in ("score", "fut_entry", "fut_exit"):
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df.columns else None
    if "trigger" not in df.columns:
        df["trigger"] = None
    return df


def pre_rupee(df: pd.DataFrame) -> pd.DataFrame:
    """Exited trades from before the rupee test (no net P&L, no exit premium): the dashboard can't count them in
    rupees, so they are left out of the closed trades (trades_core.closed_only needs an exit price)."""
    if df is None or not len(df):
        return TC.to_frame([])
    return df[df["closed"].notna() & df["exit_price"].isna()].reset_index(drop=True)


def load_real_trigger_trades(start=None, end=None, data_dir: Optional[str] = None) -> pd.DataFrame:
    """Every REAL MARKET Trade Triggers trade between start and end ("YYYY-MM-DD", inclusive; None = open).

    Reads the LIVE archives (signals.jsonl) and, for days not archived yet, the LIVE journal. The simulator's journal
    and archives are never opened, and rows from a SIM / backtest session are dropped here as well."""
    data_dir = data_dir or P.DATA_DIR
    start, end = (str(start) if start else None), (str(end) if end else None)
    inside = lambda d: not ((start and d < start) or (end and d > end))
    records, archived = [], set(HS.list_days(data_dir, SOURCE))
    for d in sorted(archived):
        if inside(d):
            try:
                records += HS.load_records(data_dir, SOURCE, d)
            except Exception as e:
                print(f"[trigger trades] could not read archive {d}: {e}")
    try:
        by_day = HS.read_events(HS.paths(data_dir, SOURCE)["journal"])
    except Exception as e:
        print(f"[trigger trades] could not read the journal: {e}")
        by_day = {}
    for d, ev in sorted(by_day.items()):
        if d not in archived and inside(d):
            records += HS.final_states(ev)
    return TC.exclude_sim(to_frame(records))


def data_mtime(data_dir: Optional[str] = None) -> float:
    """Changes when the LIVE trigger journal or an archive changes: a cache key for the page."""
    data_dir = data_dir or P.DATA_DIR
    try:
        j = os.path.getmtime(HS.paths(data_dir, SOURCE)["journal"])
    except OSError:
        j = 0.0
    return j + HS.history_mtime(data_dir, SOURCE)


def live_frame(signals, open_trades=()) -> pd.DataFrame:
    """TODAY's trades for the live Trade Triggers tab, from the engine's published records (open + closed), REAL
    MARKET only. Same columns as to_frame, plus:
      net / ltp on OPEN trades = the live P&L / premium (pnl_now / premium_now of the published open_trades: live
                                 bid minus slippage, before exit charges), so trades_core.live_kpis counts them as
                                 unrealised P&L
      strategy                 the engine's strategy name ("S5 VWAP reclaim/loss")
      trigger                  strategy + side ("S5 VWAP reclaim/loss · PE"): the setup that fired, per direction
    (The History tab's "trigger" is the strategy name alone; this tab groups by both.)"""
    recs = [r for r in signals or [] if HS.is_trade(r)]
    df = to_frame(recs)
    if not len(df):
        df["strategy"] = None
        return df
    live = {r.get("id"): r for r in recs}
    live.update({a.get("id"): a for a in open_trades or [] if a.get("id")})
    is_open = df["closed"].isna()
    df.loc[is_open, "net"] = pd.to_numeric(df.loc[is_open, "id"].map(lambda i: (live.get(i) or {}).get("pnl_now")),
                                           errors="coerce")
    df.loc[is_open, "ltp"] = pd.to_numeric(df.loc[is_open, "id"].map(lambda i: (live.get(i) or {}).get("premium_now")),
                                           errors="coerce")
    df["strategy"] = df["trigger"]
    df["trigger"] = [f"{s} · {sd}" if sd else str(s) for s, sd in zip(df["strategy"], df["side"])]
    return TC.exclude_sim(df).reset_index(drop=True)
