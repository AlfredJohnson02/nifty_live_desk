"""Trade Triggers History: a per-day archive of the automatic paper trades, built from the journal.

Source of truth: the journal (data/trade_triggers.jsonl for Upstox / LIVE, data/trade_triggers_SIM.jsonl for the
Simulator). The two are never mixed: each has its own archive folder.

    LIVE: data/history/<YYYY-MM-DD>/        SIM: data/history_SIM/<YYYY-MM-DD>/
        trades.csv      one row per paper trade taken (not shadows)
        signals.csv     every signal of the day (taken, skipped, shadow) with status and reason
        shadow.csv      trades skipped by the daily limits, with their would-have-been results
        summary.json    the day's numbers, exits by reason, per-strategy breakdown, a text summary, source hash
        signals.jsonl   the latest engine record per signal (for trade cards)
        journal.jsonl   every journal event of that day (raw)

A day is archived once it is finished (after the 15:20 square-off, via the engine's end-of-day callback, or on the
next start / History view load for any finished day). An archive is rebuilt when that day's journal lines change
(e.g. a later catch-up added trades). Building is idempotent: files are rewritten, never appended.

Definitions (History): win = net P&L > 0, loss = net P&L < 0 (square-offs count by their net result).
Rows from before the rupee test have no net P&L: they count by the sign of their futures points and add 0 rupees.
"""
import paths as P
import csv
import hashlib
import io
import json
import os
import re
import zipfile
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

SOURCES = {
    "LIVE": {"journal": "trade_triggers.jsonl", "history": "history", "daily": "daily_results.csv",
             "session": "session", "suffix": ""},
    "SIM": {"journal": "trade_triggers_SIM.jsonl", "history": "history_SIM", "daily": "daily_results_SIM.csv",
            "session": "session_SIM", "suffix": "_SIM"},
}
DAY_CLOSE = time(15, 30)
SECRET_NAMES = (".upstox_token", ".env", "secrets.toml")

TRADE_FIELDS = ["date", "signal_time", "origin", "strategy", "side", "option", "strike", "score", "confluence",
                "entry", "stop", "target", "lots", "qty", "capital_used", "exit_time", "exit_price", "exit_reason",
                "gross_pnl", "charges", "net_pnl", "r_multiple", "return_on_capital", "max_favourable_pts",
                "max_adverse_pts", "minutes_to_exit", "day_type", "flags", "id", "session"]
SIGNAL_FIELDS = ["date", "signal_time", "origin", "strategy", "side", "option", "strike", "score", "status", "shadow",
                 "reason", "entry", "stop", "target", "lots", "qty", "capital_used", "exit_time", "exit_reason",
                 "net_pnl", "confluence", "day_type", "id", "session"]
SHADOW_FIELDS = TRADE_FIELDS + ["skip_reason"]

LABELS = {"date": "Date", "signal_time": "Signal time", "origin": "Origin", "strategy": "Strategy", "side": "Side",
          "option": "Option", "strike": "Strike", "score": "Score", "confluence": "Confluence", "entry": "Entry",
          "stop": "Stop", "target": "Target", "lots": "Lots", "qty": "Qty", "capital_used": "Capital used",
          "exit_time": "Exit time", "exit_price": "Exit price", "exit_reason": "Exit reason",
          "gross_pnl": "Gross P&L", "charges": "Charges", "net_pnl": "Net P&L", "r_multiple": "R multiple",
          "return_on_capital": "Return on capital", "max_favourable_pts": "Max favourable pts",
          "max_adverse_pts": "Max adverse pts", "minutes_to_exit": "Minutes to exit", "day_type": "Day type",
          "flags": "Flags", "id": "Id", "session": "Session", "status": "Status", "shadow": "Shadow",
          "reason": "Reason", "skip_reason": "Skip reason", "trades": "Trades", "wins": "Wins",
          "losses": "Losses", "win_pct": "Win %", "avg_r": "Average R", "expectancy": "Expectancy per trade"}


# --------------------------------------------------------------------------------------------- paths
def paths(data_dir: str, source: str = "LIVE") -> dict:
    s = SOURCES[source]
    return {"journal": os.path.join(data_dir, s["journal"]), "history": os.path.join(data_dir, s["history"]),
            "daily": os.path.join(data_dir, s["daily"]), "session": os.path.join(data_dir, s["session"]),
            "suffix": s["suffix"], "source": source, "data_dir": data_dir}


START_FILE = "history_start.json"


def start_info(data_dir: str = P.DATA_DIR) -> Optional[dict]:
    """data/history_start.json written by reset_history.py ({"start_date", "reset_at", "backup"}), or None."""
    return P.start_info(data_dir or P.DATA_DIR)


def start_date(data_dir: str = P.DATA_DIR) -> Optional[str]:
    """The history start date ("YYYY-MM-DD"): journal rows, archives and daily results dated earlier are ignored."""
    return P.start_date(data_dir or P.DATA_DIR)


def source_of(journal_path: str) -> str:
    return "SIM" if "_SIM" in os.path.basename(journal_path or "") else "LIVE"


def _now_ist() -> datetime:
    try:
        from feeds import now_ist
        return now_ist()
    except Exception:
        return datetime.now()


# --------------------------------------------------------------------------------------------- journal
_ID_DAY = re.compile(r"^(\d{4})(\d{2})(\d{2})-")


def event_day(r: dict) -> Optional[str]:
    """The trading day an event belongs to: the signal's date (from its id or created), else the note time."""
    m = _ID_DAY.match(str(r.get("id") or ""))
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    for k in ("created", "logged_at", "noted_at"):
        v = str(r.get(k) or "")
        if re.match(r"^\d{4}-\d{2}-\d{2}", v):
            return v[:10]
    return None


def read_events(journal: str) -> Dict[str, List[Tuple[str, dict]]]:
    """{day: [(raw line, record), ...]} in file order. Unreadable lines are skipped."""
    out: Dict[str, List[Tuple[str, dict]]] = {}
    if not journal or not os.path.exists(journal):
        return out
    start = start_date(os.path.dirname(journal) or ".")
    with open(journal, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            d = event_day(r)
            if d and not (start and d < start):
                out.setdefault(d, []).append((line, r))
    return out


def final_states(events: Iterable[Tuple[str, dict]]) -> List[dict]:
    """Latest engine record per signal (keyed by session + id), oldest signal first. User notes are attached as
    'user_note' (TAKEN / SKIPPED)."""
    last: Dict[tuple, dict] = {}
    notes: Dict[str, str] = {}
    for _, r in events:
        ev = str(r.get("event", ""))
        if ev.startswith("USER_"):
            notes[str(r.get("id"))] = ev[5:]
            continue
        if not r.get("id") or not r.get("strategy"):
            continue
        last[(r.get("session") or "LIVE", r["id"])] = r
    out = []
    for r in last.values():
        r = dict(r)
        r["user_note"] = notes.get(str(r.get("id")), "")
        out.append(r)
    out.sort(key=lambda r: (str(r.get("created")), str(r.get("strategy")), str(r.get("session"))))
    return out


def _hash(events: Iterable[Tuple[str, dict]]) -> str:
    h = hashlib.sha1()
    for line, _ in events:
        h.update(line.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


# --------------------------------------------------------------------------------------------- rows
def is_trade(r: dict) -> bool:
    return r.get("status") in ("ACTIVE", "T1_HIT", "EXITED") and not r.get("shadow")


def _hms(v) -> str:
    s = str(v or "")
    return s[11:19] if len(s) >= 19 else s[11:16]


def _side(r):
    return "CE" if r.get("direction") == "LONG" else "PE"


def _flags(r) -> str:
    f = []
    if r.get("est_prices") or r.get("exit_est"):
        f.append("≈")
    if r.get("size_flag"):
        f.append(r["size_flag"])
    if r.get("status") in ("ACTIVE", "T1_HIT") and not r.get("shadow"):
        f.append("unfinished (no exit)")
    if r.get("net_pnl") is None and r.get("status") == "EXITED":
        f.append("pre-rupee row (no P&L)")
    return "; ".join(f)


def trade_row(r: dict) -> dict:
    return {"date": str(r.get("created", ""))[:10], "signal_time": _hms(r.get("created")),
            "origin": r.get("origin") or "LIVE", "strategy": r.get("strategy"), "side": _side(r),
            "option": r.get("option"), "strike": r.get("strike"), "score": r.get("score"),
            "confluence": ", ".join(x.split()[0] for x in r.get("confluence") or []),
            "entry": r.get("fill_entry") if r.get("fill_entry") is not None else r.get("opt_entry"),
            "stop": r.get("opt_sl"), "target": r.get("opt_t1"), "lots": r.get("lots"), "qty": r.get("qty"),
            "capital_used": r.get("capital_used"), "exit_time": _hms(r.get("exit_time")),
            "exit_price": r.get("fill_exit") if r.get("fill_exit") is not None else r.get("exit_premium"),
            "exit_reason": r.get("exit_reason") if r.get("exit_time") else "",
            "gross_pnl": r.get("gross_pnl"), "charges": r.get("charges"), "net_pnl": r.get("net_pnl"),
            "r_multiple": r.get("r_multiple") if r.get("r_multiple") is not None else r.get("result_r"),
            "return_on_capital": r.get("return_on_capital"), "max_favourable_pts": r.get("max_favourable_pts"),
            "max_adverse_pts": r.get("max_adverse_pts"), "minutes_to_exit": r.get("minutes_to_exit"),
            "day_type": r.get("day_type"), "flags": _flags(r), "id": r.get("id"), "session": r.get("session") or "LIVE",
            "_points": r.get("result_points")}


def signal_row(r: dict) -> dict:
    status = r.get("status")
    return {"date": str(r.get("created", ""))[:10], "signal_time": _hms(r.get("created")),
            "origin": r.get("origin") or "LIVE", "strategy": r.get("strategy"), "side": _side(r),
            "option": r.get("option"), "strike": r.get("strike"), "score": r.get("score"), "status": status,
            "shadow": bool(r.get("shadow")),
            "reason": (r.get("skip_reason") or r.get("exit_reason")) if status == "SKIPPED" else "",
            "entry": r.get("fill_entry") or r.get("opt_entry"), "stop": r.get("opt_sl"), "target": r.get("opt_t1"),
            "lots": r.get("lots"), "qty": r.get("qty"), "capital_used": r.get("capital_used"),
            "exit_time": _hms(r.get("exit_time")), "exit_reason": r.get("exit_reason") if r.get("exit_time") else "",
            "net_pnl": r.get("net_pnl"), "confluence": ", ".join(x.split()[0] for x in r.get("confluence") or []),
            "day_type": r.get("day_type"), "id": r.get("id"), "session": r.get("session") or "LIVE"}


def shadow_row(r: dict) -> dict:
    x = trade_row(r)
    x["skip_reason"] = r.get("skip_reason")
    x["flags"] = "; ".join(f for f in (x["flags"].replace("unfinished (no exit)", "").strip("; "),
                                       "" if r.get("exit_time") else "unfinished (no exit)") if f)
    return x


# --------------------------------------------------------------------------------------------- numbers
def _num(x) -> float:
    try:
        f = float(x)
        return 0.0 if f != f else f            # NaN -> 0
    except (TypeError, ValueError):
        return 0.0


def _has(x) -> bool:
    try:
        f = float(x)
        return f == f
    except (TypeError, ValueError):
        return False


def outcome(t: dict) -> int:
    """+1 win, -1 loss, 0 neither: by net P&L; rows without rupee P&L by the sign of their futures points."""
    v = _num(t["net_pnl"]) if _has(t.get("net_pnl")) else (_num(t.get("_points")) if _has(t.get("_points")) else 0)
    return (v > 0) - (v < 0)


def exit_class(reason) -> Optional[str]:
    r = str(reason or "")
    if not r or r == "nan":
        return None
    if r.startswith("TARGET"):
        return "TARGET"
    if r.startswith("STOP"):
        return "STOP"
    if r.startswith("SQUARE-OFF"):
        return "SQUARE-OFF"
    return "OTHER"


def _ts(day: str, hms) -> Optional[datetime]:
    s = str(hms or "")
    if not s or s == "nan":
        return None
    try:
        return datetime.fromisoformat(f"{day}T{s if len(s) > 5 else s + ':00'}")
    except ValueError:
        return None


def peak_capital(trades: List[dict]) -> float:
    ev = []
    for t in trades:
        cap = _num(t.get("capital_used"))
        t0 = _ts(str(t.get("date")), t.get("signal_time"))
        if not cap or t0 is None:
            continue
        ev.append((t0, 1, cap))
        t1 = _ts(str(t.get("date")), t.get("exit_time"))
        if t1 is not None:
            ev.append((t1, 0, -cap))
    run = peak = 0.0
    for _, _, c in sorted(ev, key=lambda e: (e[0], e[1])):
        run += c
        peak = max(peak, run)
    return round(peak, 2)


def per_strategy(trades: List[dict]) -> List[dict]:
    rows: Dict[str, dict] = {}
    for t in trades:
        x = rows.setdefault(t["strategy"], {"strategy": t["strategy"], "trades": 0, "wins": 0, "losses": 0,
                                            "net_pnl": 0.0, "_r": []})
        x["trades"] += 1
        o = outcome(t)
        x["wins"] += o > 0
        x["losses"] += o < 0
        x["net_pnl"] += _num(t.get("net_pnl"))
        if _has(t.get("r_multiple")):
            x["_r"].append(_num(t["r_multiple"]))
    out = []
    order = lambda n: (int(n.split()[0][1:]) if n.split()[0][1:].isdigit() else 99, n)
    for name in sorted(rows, key=order):
        x = rows.pop(name)
        r = x.pop("_r")
        x["win_pct"] = round(100 * x["wins"] / x["trades"], 1) if x["trades"] else None
        x["net_pnl"] = round(x["net_pnl"], 2)
        x["avg_r"] = round(sum(r) / len(r), 2) if r else None
        x["expectancy"] = round(x["net_pnl"] / x["trades"], 2) if x["trades"] else None
        out.append(x)
    return out


def summarize(day: str, trades: List[dict], shadows: List[dict], n_signals: int = 0, n_skipped: int = 0,
              day_type: Optional[str] = None) -> dict:
    """The day's numbers from its trade rows (the same function serves summary.json and the filtered views)."""
    n = len(trades)
    outs = [outcome(t) for t in trades]
    wins, losses = outs.count(1), outs.count(-1)
    exits = {"TARGET": 0, "STOP": 0, "SQUARE-OFF": 0, "OTHER": 0}
    for t in trades:
        c = exit_class(t.get("exit_reason"))
        if c:
            exits[c] += 1
    gross = round(sum(_num(t.get("gross_pnl")) for t in trades), 2)
    charges = round(sum(_num(t.get("charges")) for t in trades), 2)
    net = round(sum(_num(t.get("net_pnl")) for t in trades), 2)
    cap = round(sum(_num(t.get("capital_used")) for t in trades), 2)
    priced = [t for t in trades if _has(t.get("net_pnl"))]
    best = max(priced, key=lambda t: _num(t["net_pnl"])) if priced else None
    worst = min(priced, key=lambda t: _num(t["net_pnl"])) if priced else None
    shadow_closed = [t for t in shadows if _has(t.get("net_pnl"))]
    return {
        "date": day, "day_type": day_type or "-", "trades": n, "wins": wins, "losses": losses,
        "square_offs": exits["SQUARE-OFF"], "exits_by_reason": exits,
        "win_pct": round(100 * wins / n, 1) if n else None, "loss_pct": round(100 * losses / n, 1) if n else None,
        "ce": sum(1 for t in trades if t.get("side") == "CE"), "pe": sum(1 for t in trades if t.get("side") == "PE"),
        "capital_deployed": cap, "peak_capital": peak_capital(trades), "gross": gross, "charges": charges,
        "net": net, "return_pct": round(100 * net / cap, 2) if cap else None,
        "best_trade": {"strategy": best["strategy"], "net_pnl": round(_num(best["net_pnl"]), 2)} if best else None,
        "worst_trade": {"strategy": worst["strategy"], "net_pnl": round(_num(worst["net_pnl"]), 2)} if worst else None,
        "shadow_trades": len(shadows), "shadow_net": round(sum(_num(t["net_pnl"]) for t in shadow_closed), 2),
        "signals": n_signals, "skipped": n_skipped, "per_strategy": per_strategy(trades),
        "no_pnl": n - len(priced),          # trades without rupee P&L (before the rupee test, or unfinished)
    }


def _inr(x, sign=False):
    from triggers import inr
    return inr(x, sign=sign)


def text_summary(s: dict) -> str:
    try:
        d = datetime.fromisoformat(s["date"]).strftime("%a %d %b %Y")
    except ValueError:
        d = s["date"]
    if not s["trades"]:
        k = s.get("signals") or 0
        extra = f" ({k} signal{'' if k == 1 else 's'}, {'skipped' if k == 1 else 'all skipped'})" if k else ""
        return f"{d}: no trades{extra}."
    ex = s["exits_by_reason"]
    plural = lambda k, word: f"{k} {word}{'' if k == 1 else 's'}"
    parts = [plural(ex["TARGET"], "target"), plural(ex["STOP"], "stop"), plural(ex["SQUARE-OFF"], "square-off")]
    if ex["OTHER"]:
        parts.append(f"{ex['OTHER']} other")
    open_n = s["trades"] - sum(ex.values())
    if open_n:
        parts.append(f"{open_n} unfinished")
    net = s["net"]
    head = (f"{d}: {s['trades']} trades ({s['ce']} CE, {s['pe']} PE). " + ", ".join(parts) + ". "
            f"Win rate {s['win_pct']:.0f}%.")
    if s.get("no_pnl") == s["trades"]:
        return head + (" No rupee P&L recorded: these rows are from before the rupee paper-trading test "
                       "(wins / losses by futures points).")
    txt = (head + f" Capital deployed Rs {_inr(s['capital_deployed'])}. "
           f"Net P&L {'+' if net >= 0 else '-'}Rs {_inr(abs(net))} after Rs {_inr(s['charges'])} charges"
           + (f" ({s['return_pct']:+.1f}%)" if s.get("return_pct") is not None else "") + ".")
    if s.get("best_trade"):
        b, w = s["best_trade"], s["worst_trade"]
        fmt = lambda v: f"{'+' if v >= 0 else '-'}Rs {_inr(abs(v))}"
        txt += f" Best: {b['strategy']} {fmt(b['net_pnl'])}. Worst: {w['strategy']} {fmt(w['net_pnl'])}."
    if s.get("no_pnl"):
        txt += f" {s['no_pnl']} trades have no rupee P&L (unfinished or from before the rupee test)."
    if s.get("shadow_trades"):
        txt += (f" {s['shadow_trades']} signals skipped by the daily limits would have made "
                f"{'+' if s['shadow_net'] >= 0 else '-'}Rs {_inr(abs(s['shadow_net']))}.")
    return txt


# --------------------------------------------------------------------------------------------- building
def _write_csv(path: str, fields: List[str], rows: List[dict]):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def _write_text(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def build_day(hist_root: str, day: str, events: List[Tuple[str, dict]], source: str = "LIVE") -> dict:
    if P.before_start(day, os.path.dirname(os.path.abspath(hist_root))):
        raise ValueError(f"{day} is before the history start date: not archived")
    """Write (or rewrite) the archive of one day. Returns its summary."""
    recs = final_states(events)
    trades = [trade_row(r) for r in recs if is_trade(r)]
    shadows = [shadow_row(r) for r in recs if r.get("shadow")]
    signals = [signal_row(r) for r in recs]
    types = [r.get("day_type") for r in recs if r.get("day_type")]
    day_type = types[-1] if types else None                   # the latest market-profile reading of the day
    s = summarize(day, trades, shadows, len(signals), sum(1 for r in recs if r.get("status") == "SKIPPED"), day_type)
    s["text"] = text_summary(s)
    s.update({"source": source, "source_hash": _hash(events), "events": len(events),
              "built_at": datetime.now().isoformat(timespec="seconds")})
    d = os.path.join(hist_root, day)
    os.makedirs(d, exist_ok=True)
    _write_csv(os.path.join(d, "trades.csv"), TRADE_FIELDS, trades)
    _write_csv(os.path.join(d, "signals.csv"), SIGNAL_FIELDS, signals)
    _write_csv(os.path.join(d, "shadow.csv"), SHADOW_FIELDS, shadows)
    _write_text(os.path.join(d, "signals.jsonl"), "".join(json.dumps(r) + "\n" for r in recs))
    _write_text(os.path.join(d, "journal.jsonl"), "".join(line + "\n" for line, _ in events))
    _write_text(os.path.join(d, "summary.json"), json.dumps(s, indent=1))
    return s


def _known_days(p: dict) -> set:
    """Days the desk saw without any journal record: session folders and daily_results rows (0-trade days)."""
    out = set()
    start = start_date(p["data_dir"]) or ""
    try:
        for name in os.listdir(p["session"]):
            if re.match(r"^\d{4}-\d{2}-\d{2}$", name):
                out.add(name)
    except OSError:
        pass
    try:
        with open(p["daily"], newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if re.match(r"^\d{4}-\d{2}-\d{2}$", r.get("date", "")):
                    out.add(r["date"])
    except OSError:
        pass
    return {d for d in out if d >= start}


def finished(day: str, now: datetime) -> bool:
    d = date.fromisoformat(day)
    return d < now.date() or (d == now.date() and now.time() >= DAY_CLOSE)


def ensure_archives(data_dir: str = P.DATA_DIR, source: str = "LIVE", now: Optional[datetime] = None,
                    force_days: Iterable[str] = ()) -> List[str]:
    """Archive every finished day that has no archive yet, or whose journal lines changed. force_days are built even
    if not yet 'finished' (the engine calls this after the 15:20 square-off). Returns the days (re)built.
    Never raises: problems are printed and skipped (writes must never stop the desk)."""
    built = []
    try:
        p = paths(data_dir, source)
        now = now or _now_ist()
        by_day = read_events(p["journal"])
        days = set(by_day) | _known_days(p)
        force = set(force_days)
        for day in sorted(days):
            try:
                if day not in force and not finished(day, now):
                    continue
                ev = by_day.get(day, [])
                summ = os.path.join(p["history"], day, "summary.json")
                if os.path.exists(summ):
                    try:
                        with open(summ, encoding="utf-8") as f:
                            if json.load(f).get("source_hash") == _hash(ev):
                                continue
                    except (OSError, ValueError):
                        pass
                build_day(p["history"], day, ev, source)
                built.append(day)
            except Exception as e:
                print(f"[history] could not archive {day}: {e}")
    except Exception as e:
        print(f"[history] archive check failed: {e}")
    return built


def archive_after_session(journal_path: str, day) -> List[str]:
    """Called by the trigger bridge after the 15:20 square-off: archive today (and any earlier day missing)."""
    data_dir = os.path.dirname(journal_path) or "."
    return ensure_archives(data_dir, source_of(journal_path), force_days=[str(day)])


# --------------------------------------------------------------------------------------------- reading
def list_days(data_dir: str, source: str) -> List[str]:
    root = paths(data_dir, source)["history"]
    start = start_date(data_dir) or ""
    try:
        return sorted((d for d in os.listdir(root) if d >= start
                       and os.path.exists(os.path.join(root, d, "summary.json"))), reverse=True)
    except OSError:
        return []


def history_mtime(data_dir: str, source: str) -> float:
    """Changes whenever any archive is (re)built (cache key for the page)."""
    root = paths(data_dir, source)["history"]
    m = 0.0
    for d in list_days(data_dir, source):
        try:
            m = max(m, os.path.getmtime(os.path.join(root, d, "summary.json")))
        except OSError:
            pass
    return m + len(list_days(data_dir, source))


def load_summary(data_dir: str, source: str, day: str) -> dict:
    with open(os.path.join(paths(data_dir, source)["history"], day, "summary.json"), encoding="utf-8") as f:
        return json.load(f)


def load_rows(data_dir: str, source: str, day: str, name: str) -> List[dict]:
    """Rows of trades.csv / signals.csv / shadow.csv with numbers converted back (blank -> None)."""
    path = os.path.join(paths(data_dir, source)["history"], day, name)
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k, v in list(r.items()):
            if v == "":
                r[k] = None
            elif k in ("signal_time", "exit_time", "date", "id", "option", "strategy", "side", "origin",
                       "exit_reason", "flags", "confluence", "day_type", "session", "status", "reason", "skip_reason"):
                continue
            elif k == "shadow":
                r[k] = v == "True"
            else:
                try:
                    r[k] = float(v)
                except ValueError:
                    pass
    return rows


def load_records(data_dir: str, source: str, day: str) -> List[dict]:
    path = os.path.join(paths(data_dir, source)["history"], day, "signals.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def load_journal_day(data_dir: str, source: str, day: str) -> List[dict]:
    path = os.path.join(paths(data_dir, source)["history"], day, "journal.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def load_all(data_dir: str, source: str) -> dict:
    """Everything for the History tab: {"days": [summary...] newest first, "trades": [...], "shadows": [...],
    "signals": [...]}."""
    days, trades, shadows, signals = [], [], [], []
    for d in list_days(data_dir, source):
        try:
            days.append(load_summary(data_dir, source, d))
            trades += load_rows(data_dir, source, d, "trades.csv")
            shadows += load_rows(data_dir, source, d, "shadow.csv")
            signals += load_rows(data_dir, source, d, "signals.csv")
        except Exception as e:
            print(f"[history] could not read {d}: {e}")
    return {"days": days, "trades": trades, "shadows": shadows, "signals": signals}


# --------------------------------------------------------------------------------------------- filters / tables
def apply_filters(rows: List[dict], start: Optional[str] = None, end: Optional[str] = None,
                  strategies: Optional[Iterable[str]] = None, sides: Optional[Iterable[str]] = None,
                  origins: Optional[Iterable[str]] = None) -> List[dict]:
    strategies, sides, origins = (set(x) if x else None for x in (strategies, sides, origins))
    out = []
    for r in rows:
        d = str(r.get("date"))
        if (start and d < start) or (end and d > end):
            continue
        if strategies is not None and r.get("strategy") not in strategies:
            continue
        if sides is not None and r.get("side") not in sides:
            continue
        if origins is not None and (r.get("origin") or "LIVE") not in origins:
            continue
        out.append(r)
    return out


def daily_rows(days: List[dict], trades: List[dict], shadows: List[dict],
               start: Optional[str] = None, end: Optional[str] = None) -> List[dict]:
    """One summary per archived day in the range (0-trade days included), newest first, from the given (possibly
    filtered) trade and shadow rows."""
    by_t: Dict[str, list] = {}
    by_s: Dict[str, list] = {}
    for t in trades:
        by_t.setdefault(str(t["date"]), []).append(t)
    for t in shadows:
        by_s.setdefault(str(t["date"]), []).append(t)
    out = []
    for meta in days:
        d = meta["date"]
        if (start and d < start) or (end and d > end):
            continue
        s = summarize(d, by_t.get(d, []), by_s.get(d, []), meta.get("signals", 0), meta.get("skipped", 0),
                      meta.get("day_type"))
        out.append(s)
    out.sort(key=lambda s: s["date"], reverse=True)
    return out


def table_row(s: dict) -> dict:
    """A summary as one row of the all-days table."""
    b, w = s.get("best_trade"), s.get("worst_trade")
    return {"Date": s["date"], "Day type": s.get("day_type") or "-", "Trades": s["trades"], "Wins": s["wins"],
            "Losses": s["losses"], "Square-offs": s["square_offs"], "Targets": s["exits_by_reason"]["TARGET"],
            "Stops": s["exits_by_reason"]["STOP"], "Win %": s["win_pct"], "Loss %": s["loss_pct"],
            "Capital deployed": s["capital_deployed"], "Peak capital in use": s["peak_capital"],
            "Gross P&L": s["gross"], "Charges": s["charges"], "Net P&L": s["net"],
            "Return on capital %": s["return_pct"],
            "Best trade": f"{b['strategy']} {b['net_pnl']:+,.0f}" if b else "",
            "Worst trade": f"{w['strategy']} {w['net_pnl']:+,.0f}" if w else "",
            "Shadow net (skipped by limits)": s["shadow_net"]}


def totals(summaries: List[dict]) -> dict:
    n = sum(s["trades"] for s in summaries)
    wins = sum(s["wins"] for s in summaries)
    losses = sum(s["losses"] for s in summaries)
    net = round(sum(s["net"] for s in summaries), 2)
    cap = round(sum(s["capital_deployed"] for s in summaries), 2)
    days = len(summaries)
    return {"days": days, "trades": n, "wins": wins, "losses": losses,
            "square_offs": sum(s["square_offs"] for s in summaries),
            "win_pct": round(100 * wins / n, 1) if n else None, "loss_pct": round(100 * losses / n, 1) if n else None,
            "gross": round(sum(s["gross"] for s in summaries), 2),
            "charges": round(sum(s["charges"] for s in summaries), 2), "net": net,
            "avg_net_per_day": round(net / days, 2) if days else None, "capital_deployed": cap,
            "return_pct": round(100 * net / cap, 2) if cap else None,
            "shadow_net": round(sum(s["shadow_net"] for s in summaries), 2),
            "peak_capital": max((s["peak_capital"] for s in summaries), default=0.0)}


def totals_row(t: dict) -> dict:
    return {"Date": f"TOTAL ({t['days']} days)", "Day type": f"avg net/day {t['avg_net_per_day'] or 0:+,.0f}",
            "Trades": t["trades"], "Wins": t["wins"], "Losses": t["losses"], "Square-offs": t["square_offs"],
            "Targets": None, "Stops": None, "Win %": t["win_pct"], "Loss %": t["loss_pct"],
            "Capital deployed": t["capital_deployed"], "Peak capital in use": t["peak_capital"],
            "Gross P&L": t["gross"], "Charges": t["charges"], "Net P&L": t["net"],
            "Return on capital %": t["return_pct"], "Best trade": "", "Worst trade": "",
            "Shadow net (skipped by limits)": t["shadow_net"]}


def equity_rows(summaries: List[dict]) -> List[dict]:
    run = peak = 0.0
    out = []
    for s in sorted(summaries, key=lambda s: s["date"]):
        run += s["net"]
        peak = max(peak, run)
        out.append({"Date": s["date"], "Net P&L": round(s["net"], 2), "Cumulative": round(run, 2),
                    "Drawdown": round(run - peak, 2)})
    return out


def since_start(summaries: List[dict], trades: List[dict]) -> dict:
    eq = equity_rows(summaries)
    traded = [s for s in summaries if s["trades"]]
    return {"equity": eq, "max_drawdown": min((e["Drawdown"] for e in eq), default=0.0),
            "best": max(traded, key=lambda s: s["net"]) if traded else None,
            "worst": min(traded, key=lambda s: s["net"]) if traded else None,
            "per_strategy": per_strategy(trades), "totals": totals(summaries)}


def per_strategy_by_day(trades: List[dict]) -> List[dict]:
    by: Dict[str, list] = {}
    for t in trades:
        by.setdefault(str(t["date"]), []).append(t)
    out = []
    for d in sorted(by):
        for x in per_strategy(by[d]):
            out.append({"date": d, **x})
    return out


# --------------------------------------------------------------------------------------------- Excel
def _df(rows: List[dict], fields: Optional[List[str]] = None):
    import pandas as pd
    df = pd.DataFrame(rows, columns=fields) if fields else pd.DataFrame(rows)
    df = df.drop(columns=[c for c in df.columns if str(c).startswith("_")], errors="ignore")
    return df.rename(columns=LABELS)


MONEY_WORDS = ("Capital", "capital", "P&L", "pnl", "Charges", "charges", "Gross", "gross", "Net", "net",
               "Cumulative", "Drawdown", "Expectancy", "expectancy")
PRICE_COLS = ("Entry", "Stop", "Target", "Exit price")


def _format_sheet(ws, df):
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    bold = Font(bold=True)
    green, red = PatternFill("solid", fgColor="C6EFCE"), PatternFill("solid", fgColor="FFC7CE")
    rupee = '"₹"#,##0.00;[Red]-"₹"#,##0.00'
    for c in ws[1]:
        c.font = bold
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2" if ws.max_column < 3 else "B2"
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions
    for j, col in enumerate(df.columns, start=1):
        name = str(col)
        letter = get_column_letter(j)
        width = max([len(name)] + [len(str(v)) for v in df[col].head(500).tolist()]) + 2
        ws.column_dimensions[letter].width = min(max(width, 8), 60)
        money = any(w in name for w in MONEY_WORDS) and "%" not in name and name != "Return on capital"
        is_pnl = name in ("Net P&L", "net_pnl", "Net", "net", "Shadow net (skipped by limits)", "Cumulative")
        for i in range(2, ws.max_row + 1):
            cell = ws.cell(row=i, column=j)
            if isinstance(cell.value, (int, float)):
                if money:
                    cell.number_format = rupee
                elif name in PRICE_COLS:
                    cell.number_format = "#,##0.00"
                elif name == "Return on capital":
                    cell.number_format = "0.00%"
                if is_pnl and cell.value:
                    cell.fill = green if cell.value > 0 else red


def _xlsx(sheets: List[Tuple[str, object]]) -> bytes:
    import pandas as pd
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, df in sheets:
            df.to_excel(w, sheet_name=name[:31], index=False)
            _format_sheet(w.sheets[name[:31]], df)
    return buf.getvalue()


def _kv_df(pairs: List[Tuple[str, object]]):
    import pandas as pd
    return pd.DataFrame(pairs, columns=["Item", "Value"])


def day_excel(data_dir: str, source: str, day: str) -> bytes:
    """Nifty_triggers_<date>.xlsx: Summary, Trades, Per strategy, All signals, Shadow trades, Raw journal."""
    import pandas as pd
    s = load_summary(data_dir, source, day)
    ex = s["exits_by_reason"]
    kv = [("Date", s["date"]), ("Source", source), ("Day type", s.get("day_type")), ("Trades", s["trades"]),
          ("Wins (net > 0)", s["wins"]), ("Losses (net < 0)", s["losses"]), ("Win %", s["win_pct"]),
          ("Loss %", s["loss_pct"]), ("Capital deployed", s["capital_deployed"]),
          ("Peak capital in use", s["peak_capital"]), ("Gross P&L", s["gross"]), ("Charges", s["charges"]),
          ("Net P&L", s["net"]), ("Return on capital %", s["return_pct"]),
          ("Shadow trades (skipped by limits)", s["shadow_trades"]), ("Shadow net", s["shadow_net"]),
          ("Signals", s["signals"]), ("Skipped", s["skipped"]),
          ("Exits: TARGET", ex["TARGET"]), ("Exits: STOP", ex["STOP"]), ("Exits: SQUARE-OFF", ex["SQUARE-OFF"]),
          ("Exits: OTHER", ex["OTHER"]), ("Summary", s.get("text"))]
    summary = _kv_df(kv)
    raw = load_journal_day(data_dir, source, day)
    raw_df = pd.DataFrame([{k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in r.items()}
                           for r in raw])
    return _xlsx([("Summary", summary),
                  ("Trades", _df(load_rows(data_dir, source, day, "trades.csv"), TRADE_FIELDS)),
                  ("Per strategy", _df(s.get("per_strategy") or [],
                                       ["strategy", "trades", "wins", "losses", "win_pct", "net_pnl", "avg_r",
                                        "expectancy"])),
                  ("All signals", _df(load_rows(data_dir, source, day, "signals.csv"), SIGNAL_FIELDS)),
                  ("Shadow trades", _df(load_rows(data_dir, source, day, "shadow.csv"), SHADOW_FIELDS)),
                  ("Raw journal", raw_df)])


def history_excel(days: List[dict], trades: List[dict], shadows: List[dict], signals: List[dict]) -> bytes:
    """Nifty_triggers_history_<from>to<to>.xlsx from already-filtered data."""
    import pandas as pd
    summ = sorted(days, key=lambda s: s["date"], reverse=True)
    daily = pd.DataFrame([table_row(s) for s in summ] + ([totals_row(totals(summ))] if summ else []))
    ps_cols = ["strategy", "trades", "wins", "losses", "win_pct", "net_pnl", "avg_r", "expectancy"]
    return _xlsx([("Daily summary", daily),
                  ("All trades", _df(trades, TRADE_FIELDS)),
                  ("All signals", _df(signals, SIGNAL_FIELDS)),
                  ("Per strategy", _df(per_strategy(trades), ps_cols)),
                  ("Per strategy by day", _df(per_strategy_by_day(trades), ["date"] + ps_cols)),
                  ("Equity curve", pd.DataFrame(equity_rows(summ), columns=["Date", "Net P&L", "Cumulative",
                                                                            "Drawdown"])),
                  ("Shadow trades", _df(shadows, SHADOW_FIELDS))])


def raw_zip(data_dir: str, source: str) -> bytes:
    """The journal, the history archive, the daily results and the minute data (if present) for one source.
    Never includes secrets (.upstox_token, .env, secrets.toml)."""
    p = paths(data_dir, source)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        def add(path):
            if any(sec in os.path.basename(path) for sec in SECRET_NAMES) or not os.path.isfile(path):
                return
            z.write(path, os.path.relpath(path, os.path.dirname(os.path.abspath(data_dir)) or "."))
        add(p["journal"])
        add(p["daily"])
        for root in (p["history"], p["session"]):
            for dirpath, _, files in os.walk(root):
                for fn in files:
                    if not fn.endswith(".tmp"):
                        add(os.path.join(dirpath, fn))
    return buf.getvalue()


def file_names(source: str, day: Optional[str] = None, start: Optional[str] = None, end: Optional[str] = None) -> dict:
    sfx = SOURCES[source]["suffix"]
    return {"day": f"Nifty_triggers_{day}{sfx}.xlsx", "history": f"Nifty_triggers_history_{start}to{end}{sfx}.xlsx",
            "zip": f"Nifty_triggers_raw{sfx}_{date.today():%Y-%m-%d}.zip"}
