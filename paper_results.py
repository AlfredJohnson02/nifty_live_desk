"""Results of the AUTOMATIC PAPER-TRADING TEST (Trade Triggers): today's outcome in rupees, the end-of-day row in
data/daily_results.csv, and the "since start" statistics from the journal.

Everything works on signal dicts (triggers.Signal.to_json() or the journal's latest record per signal), so the same
code serves the live engine, the page and the journal. A real trade = status ACTIVE / T1_HIT / EXITED and not
shadow. Shadow trades (skipped only by a daily limit, still followed) are reported separately and never counted in
the day's P&L.
"""
import paths as P
import csv
import io
import json
import os
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional

OPEN_STATES = ("ACTIVE", "T1_HIT")


def _cfg(cfg, name, default=None):
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        return cfg.get(name, default)
    if name == "max_trades_per_day" and hasattr(cfg, "eff"):
        return cfg.eff(name)
    return getattr(cfg, name, default)


def is_trade(r: dict) -> bool:
    return r.get("status") in ("ACTIVE", "T1_HIT", "EXITED") and not r.get("shadow")


def is_closed(r: dict) -> bool:
    return r.get("status") == "EXITED" and not r.get("shadow") and r.get("net_pnl") is not None


def exit_kind(r: dict) -> str:
    reason = str(r.get("exit_reason") or "")
    if reason.startswith("TARGET"):
        return "win"
    if reason.startswith("STOP"):
        return "loss"
    if reason.startswith("SQUARE-OFF"):
        return "square"
    return "other"


def _t(x) -> Optional[datetime]:
    if isinstance(x, datetime):
        return x
    try:
        return datetime.fromisoformat(str(x)) if x else None
    except ValueError:
        return None


def peak_capital(trades: Iterable[dict], now: Optional[datetime] = None) -> float:
    """Largest capital in use at one moment (trades still open count until now). Exits before entries at the
    same timestamp."""
    ev = []
    for r in trades:
        t0, cap = _t(r.get("created")), r.get("capital_used") or 0.0
        if t0 is None or not cap:
            continue
        ev.append((t0, 1, cap))
        t1 = _t(r.get("exit_time"))
        if t1 is not None:
            ev.append((t1, 0, -cap))
    run = peak = 0.0
    for _, _, c in sorted(ev, key=lambda e: (e[0], e[1])):
        run += c
        peak = max(peak, run)
    return round(peak, 2)


def _strategy_rows(trades: List[dict]) -> List[dict]:
    rows: Dict[str, dict] = {}
    for r in trades:
        if not is_closed(r):
            continue
        x = rows.setdefault(r["strategy"], {"Strategy": r["strategy"], "Trades": 0, "Wins": 0, "Losses": 0,
                                            "Squared-off": 0, "_net": 0.0, "_r": []})
        x["Trades"] += 1
        k = exit_kind(r)
        x["Wins"] += k == "win"
        x["Losses"] += k == "loss"
        x["Squared-off"] += k == "square"
        x["_net"] += r["net_pnl"]
        if r.get("r_multiple") is not None:
            x["_r"].append(r["r_multiple"])
    out = []
    order = lambda n: (int(n.split()[0][1:]) if n.split()[0][1:].isdigit() else 99, n)
    for name in sorted(rows, key=order):
        x = rows[name]
        out.append({"Strategy": name, "Trades": x["Trades"], "Wins": x["Wins"], "Losses": x["Losses"],
                    "Squared-off": x["Squared-off"],
                    "Win rate %": round(100 * x["Wins"] / x["Trades"], 0) if x["Trades"] else None,
                    "Net P&L Rs": round(x["_net"], 2),
                    "Avg R": round(sum(x["_r"]) / len(x["_r"]), 2) if x["_r"] else None,
                    "Expectancy Rs": round(x["_net"] / x["Trades"], 2) if x["Trades"] else None})
    return out


def trade_rows(records: Iterable[dict], shadow: bool = False) -> List[dict]:
    """One row per real trade (or per shadow trade with shadow=True), oldest first."""
    out = []
    for r in sorted(records, key=lambda r: (str(r.get("created")), r.get("strategy", ""))):
        if shadow != bool(r.get("shadow")) or (not shadow and not is_trade(r)):
            continue
        out.append({
            "Date": str(r.get("created", ""))[:10], "Time": str(r.get("created", ""))[11:16],
            "Strategy": r.get("strategy"), "Side": "CE" if r.get("direction") == "LONG" else "PE",
            "Option": r.get("option"), "Entry": r.get("fill_entry") or r.get("opt_entry"),
            "Stop": r.get("opt_sl"), "Target": r.get("opt_t1"), "Lots": r.get("lots"), "Qty": r.get("qty"),
            "Capital": r.get("capital_used"), "Flag": r.get("size_flag") or "",
            "Exit time": str(r.get("exit_time") or "")[11:16],
            "Exit price": r.get("fill_exit") if r.get("fill_exit") is not None else r.get("exit_premium"),
            "Reason": (r.get("exit_reason") or ("OPEN" if r.get("status") in OPEN_STATES or shadow else "")),
            "Gross P&L": r.get("gross_pnl"), "Charges": r.get("charges"), "Net P&L": r.get("net_pnl"),
            "R": r.get("r_multiple"),
            "Skip reason": r.get("skip_reason") if shadow else "",
            "Prices": ("≈" if r.get("est_prices") or r.get("exit_est") else ""), "Origin": r.get("origin", "LIVE"),
        })
    return out


def day_report(records: List[dict], cfg=None, now: Optional[datetime] = None) -> dict:
    """KPIs, per-strategy table, trades / shadow tables and the cumulative net P&L line for ONE session."""
    trades = [r for r in records if is_trade(r)]
    closed = [r for r in trades if is_closed(r)]
    opened = [r for r in trades if r.get("status") in OPEN_STATES]
    shadows = [r for r in records if r.get("shadow")]
    shadow_closed = [r for r in shadows if r.get("net_pnl") is not None]
    other_skips = [r for r in records if r.get("status") == "SKIPPED" and not r.get("shadow")]
    kinds = [exit_kind(r) for r in closed]
    gross = round(sum(r.get("gross_pnl") or 0.0 for r in closed), 2)
    charges = round(sum(r.get("charges") or 0.0 for r in closed), 2)
    net = round(sum(r.get("net_pnl") or 0.0 for r in closed), 2)
    cap = round(sum(r.get("capital_used") or 0.0 for r in trades), 2)
    reasons: Dict[str, int] = {}
    for r in other_skips:
        k = str(r.get("skip_reason") or r.get("exit_reason") or "other")
        reasons[k] = reasons.get(k, 0) + 1
    curve, run = [], 0.0
    for r in sorted(closed, key=lambda r: str(r.get("exit_time"))):
        run += r["net_pnl"]
        curve.append({"time": str(r.get("exit_time"))[11:16], "net": round(run, 2), "strategy": r.get("strategy")})
    return {
        "trades": len(trades), "closed": len(closed), "open": len(opened),
        "max_trades": _cfg(cfg, "max_trades_per_day"), "max_capital": _cfg(cfg, "max_capital_per_day"),
        "wins": kinds.count("win"), "losses": kinds.count("loss"), "squared_off": kinds.count("square"),
        "other_exits": kinds.count("other"),
        "win_rate": round(100 * kinds.count("win") / len(closed), 1) if closed else None,
        "gross": gross, "charges": charges, "net": net, "capital_used": cap,
        "open_capital": round(sum(r.get("capital_used") or 0.0 for r in opened), 2),
        "peak_capital": peak_capital(trades, now),
        "net_return": round(net / cap, 4) if cap else None,
        "flagged": sum(1 for r in trades if r.get("size_flag")),
        "skipped_by_limit": len(shadows), "shadow_closed": len(shadow_closed),
        "shadow_net": round(sum(r["net_pnl"] for r in shadow_closed), 2),
        "other_skips": len(other_skips), "other_skip_reasons": reasons,
        "per_strategy": _strategy_rows(trades),
        "per_strategy_net": {x["Strategy"].split()[0]: x["Net P&L Rs"] for x in _strategy_rows(trades)},
        "curve": curve,
        "trades_table": trade_rows(records), "shadow_table": trade_rows(records, shadow=True),
    }


# --------------------------------------------------------------------------------------------- daily_results.csv
DAILY_FIELDS = ["date", "session", "trades", "wins", "losses", "squared_off", "skipped_by_limit", "shadow_net",
                "gross", "charges", "net", "capital_deployed", "peak_capital", "per_strategy_net"]


def daily_row(day: date, rep: dict, session: str = "LIVE") -> dict:
    return {"date": str(day), "session": session, "trades": rep["trades"], "wins": rep["wins"],
            "losses": rep["losses"], "squared_off": rep["squared_off"], "skipped_by_limit": rep["skipped_by_limit"],
            "shadow_net": rep["shadow_net"], "gross": rep["gross"], "charges": rep["charges"], "net": rep["net"],
            "capital_deployed": rep["capital_used"], "peak_capital": rep["peak_capital"],
            "per_strategy_net": json.dumps(rep["per_strategy_net"], sort_keys=True)}


def write_daily_row(path: str, row: dict):
    """One row per session: a row for the same date and session is replaced (a replay after a restart rebuilds the
    same day), anything else is kept. A day before the history start date (reset_history.py) is never written."""
    if P.before_start(row.get("date"), os.path.dirname(os.path.abspath(path))):
        print(f"[results] {row.get('date')} is before the history start date: daily result not saved")
        return
    rows = []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f)
                    if not (r.get("date") == row["date"] and r.get("session", "LIVE") == row["session"])]
    rows.append(row)
    rows.sort(key=lambda r: (r.get("date", ""), r.get("session", "")))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=DAILY_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def read_daily_csv(path: str) -> List[dict]:
    if not path or not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    start = P.start_date(os.path.dirname(os.path.abspath(path)))   # rows before the history start are ignored
    return [r for r in rows if not start or str(r.get("date", "")) >= start]


def to_csv(rows: List[dict]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def summary_text(rep: dict, day, session: str = "LIVE") -> str:
    """End-of-day summary (email body / screen)."""
    from triggers import inr
    L = [f"Paper-trading test, {day} ({session})",
         f"Trades {rep['trades']} / {rep['max_trades'] or '-'} · capital Rs {inr(rep['capital_used'])} / "
         f"{inr(rep['max_capital']) if rep['max_capital'] else '-'} · peak in use Rs {inr(rep['peak_capital'])}",
         f"Wins {rep['wins']} · losses {rep['losses']} · squared-off {rep['squared_off']} · win rate "
         f"{rep['win_rate'] if rep['win_rate'] is not None else '-'}%",
         f"Gross Rs {inr(rep['gross'], sign=True)} · charges Rs {inr(rep['charges'])} · NET Rs {inr(rep['net'], sign=True)}",
         f"Skipped by daily limits: {rep['skipped_by_limit']} (shadow net Rs {inr(rep['shadow_net'], sign=True)}) · "
         f"other skips {rep['other_skips']}", ""]
    for x in rep["per_strategy"]:
        L.append(f"  {x['Strategy']:<22} {x['Trades']} trades, {x['Wins']}W/{x['Losses']}L, "
                 f"net Rs {inr(x['Net P&L Rs'], sign=True)}")
    L.append("\nPaper trades only (no orders placed). Charges are estimates. Not financial advice.")
    return "\n".join(L)


# --------------------------------------------------------------------------------------------- since start
def since_start(records: List[dict]) -> dict:
    """Across every day in the journal (latest record per signal). Only closed trades with rupee results count;
    older rows from before the rupee test (no net_pnl) are left out."""
    days: Dict[tuple, dict] = {}
    closed = [r for r in records if is_closed(r)]
    for r in closed:
        key = (str(r.get("created", ""))[:10], r.get("session") or "LIVE")
        x = days.setdefault(key, {"day": key[0], "session": key[1], "trades": 0, "wins": 0, "losses": 0,
                                  "gross": 0.0, "charges": 0.0, "net": 0.0, "shadow_net": 0.0})
        x["trades"] += 1
        k = exit_kind(r)
        x["wins"] += k == "win"
        x["losses"] += k == "loss"
        x["gross"] += r.get("gross_pnl") or 0.0
        x["charges"] += r.get("charges") or 0.0
        x["net"] += r["net_pnl"]
    shadow_total = 0.0
    for r in records:
        if r.get("shadow") and r.get("net_pnl") is not None:
            shadow_total += r["net_pnl"]
            key = (str(r.get("created", ""))[:10], r.get("session") or "LIVE")
            if key in days:
                days[key]["shadow_net"] += r["net_pnl"]
    daily = [dict(v, gross=round(v["gross"], 2), charges=round(v["charges"], 2), net=round(v["net"], 2),
                  shadow_net=round(v["shadow_net"], 2)) for _, v in sorted(days.items())]
    eq, run, peak, mdd = [], 0.0, 0.0, 0.0
    for d in daily:
        run += d["net"]
        peak = max(peak, run)
        mdd = min(mdd, run - peak)
        eq.append({"day": d["day"] + ("" if d["session"] == "LIVE" else f" {d['session']}"), "equity": round(run, 2)})
    best = max(daily, key=lambda d: d["net"]) if daily else None
    worst = min(daily, key=lambda d: d["net"]) if daily else None
    return {"daily": daily, "equity": eq, "per_strategy": _strategy_rows(closed),
            "total_net": round(run, 2), "trades": len(closed), "best": best, "worst": worst,
            "max_drawdown": round(mdd, 2), "shadow_total": round(shadow_total, 2)}
