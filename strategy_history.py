"""Engine A history: a per-day archive of the "Trades & Claude" paper trades, and the analysis over a date range.

Source of truth: the journal (strategy_journal.py). LIVE and SIM are never mixed:

    LIVE: data/strategy_journal.jsonl     -> data/strategy_history/<YYYY-MM-DD>/
    SIM:  data/strategy_journal_SIM.jsonl -> data/strategy_history_SIM/<YYYY-MM-DD>/
        trades.csv      one row per trade (final state)
        summary.json    the day's numbers, exits by reason, Claude counts, skipped signals, a plain-English summary,
                        the journal hash it was built from
        journal.jsonl   every journal line of that day (raw)

A day is archived after the square-off (StrategyJournal.after_square_off), and on start for any finished day that has
no archive yet. A day is rebuilt when its journal lines change (hash). Building is idempotent: files are rewritten.
Win = net P&L > 0, loss = net P&L < 0 (after charges).
"""
import csv
import hashlib
import io
import json
import os
import re
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

import paths as P

SOURCES = {"LIVE": {"journal": "strategy_journal.jsonl", "history": "strategy_history", "session": "session",
                    "suffix": ""},
           "SIM": {"journal": "strategy_journal_SIM.jsonl", "history": "strategy_history_SIM",
                   "session": "session_SIM", "suffix": "_SIM"}}
DAY_CLOSE = time(15, 30)
EXITS = ("TARGET", "STOPPED", "SQUARED_OFF")
TRADE_FIELDS = ["date", "id", "session", "origin", "opened", "closed", "option", "strike", "side", "delta", "iv",
                "entry", "initial_sl", "sl", "sl_moves", "target", "exit_price", "exit_reason", "stop_kind", "lots",
                "qty", "capital_used", "size_flag", "gross", "charges", "net", "r_multiple", "return_on_capital",
                "max_premium", "min_premium", "max_favourable", "max_adverse", "minutes_held", "confirmations",
                "reasons", "fut_entry", "fut_exit", "claude_verdict", "claude_confidence", "claude_reasoning"]
TEXT_FIELDS = {"date", "id", "session", "origin", "opened", "closed", "option", "side", "sl_moves", "exit_reason",
               "stop_kind", "size_flag", "reasons", "claude_verdict", "claude_confidence", "claude_reasoning"}
LABELS = {"date": "Date", "id": "Id", "session": "Session", "origin": "Origin", "opened": "Opened",
          "closed": "Closed", "option": "Option", "strike": "Strike", "side": "Side", "delta": "Delta", "iv": "IV %",
          "entry": "Entry", "initial_sl": "Initial SL", "sl": "SL", "sl_moves": "SL moves", "target": "Target",
          "exit_price": "Exit price", "exit_reason": "Exit reason", "stop_kind": "Stop kind", "lots": "Lots",
          "qty": "Qty", "capital_used": "Capital used", "size_flag": "Size flag", "gross": "Gross P&L",
          "charges": "Charges", "net": "Net P&L", "r_multiple": "R multiple",
          "return_on_capital": "Return on capital", "max_premium": "Max premium", "min_premium": "Min premium",
          "max_favourable": "Max favourable", "max_adverse": "Max adverse", "minutes_held": "Minutes held",
          "confirmations": "Confirmations", "reasons": "Reasons", "fut_entry": "Futures at entry",
          "fut_exit": "Futures at exit", "claude_verdict": "Claude", "claude_confidence": "Claude confidence",
          "claude_reasoning": "Claude reasoning"}
SECRET_NAMES = (".upstox_token", ".env", "secrets.toml")


# --------------------------------------------------------------------------------------------- paths / journal
def paths(data_dir: str, source: str = "LIVE") -> dict:
    s = SOURCES[source]
    return {"journal": os.path.join(data_dir, s["journal"]), "history": os.path.join(data_dir, s["history"]),
            "session": os.path.join(data_dir, s["session"]), "suffix": s["suffix"], "source": source,
            "data_dir": data_dir}


def _now_ist() -> datetime:
    try:
        from feeds import now_ist
        return now_ist()
    except Exception:
        return datetime.now()


def read_events(journal: str) -> Dict[str, List[Tuple[str, dict]]]:
    """{day: [(raw line, record), ...]} in file order; days before the history start date are left out."""
    out: Dict[str, List[Tuple[str, dict]]] = {}
    if not journal or not os.path.exists(journal):
        return out
    start = P.start_date(os.path.dirname(journal) or ".")
    with open(journal, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            d = str(r.get("date") or "")
            if re.match(r"^\d{4}-\d{2}-\d{2}$", d) and not (start and d < start):
                out.setdefault(d, []).append((line, r))
    return out


def _hash(events: Iterable[Tuple[str, dict]]) -> str:
    h = hashlib.sha1()
    for line, _ in events:
        h.update(line.encode("utf-8") + b"\n")
    return h.hexdigest()


def final_trades(events: Iterable[Tuple[str, dict]]) -> List[dict]:
    """The final state of every trade (its last ENTRY / SL_MOVED / EXIT line), origin = its ENTRY's origin."""
    last: Dict[tuple, dict] = {}
    origin: Dict[tuple, str] = {}
    for _, r in events:
        if r.get("event") not in ("ENTRY", "SL_MOVED", "EXIT"):
            continue
        k = (r.get("session"), r.get("id"))
        if r.get("event") == "ENTRY" or k not in origin:
            origin.setdefault(k, r.get("origin") or "LIVE")
        last[k] = r
    out = []
    for k, r in last.items():
        out.append(dict(r, origin=origin.get(k, r.get("origin"))))
    out.sort(key=lambda r: (str(r.get("date")), str(r.get("opened")), str(r.get("session"))))
    return out


def skipped(events) -> List[dict]:
    return [r for _, r in events if r.get("event") == "SKIPPED"]


def claude_views(events) -> List[dict]:
    return [r for _, r in events if r.get("event") == "CLAUDE_VIEW"]


# --------------------------------------------------------------------------------------------- rows
def _sl_moves_text(moves) -> str:
    return "; ".join(f"{str(m.get('time'))[:5]} {m.get('from')}→{m.get('to')}" for m in moves or [])


def trade_row(r: dict) -> dict:
    c = r.get("claude") or {}
    closed = r.get("exit_price") is not None
    return {"date": r.get("date"), "id": r.get("id"), "session": r.get("session") or "LIVE",
            "origin": r.get("origin") or "LIVE", "opened": r.get("opened"), "closed": r.get("closed") if closed else None,
            "option": r.get("option"), "strike": r.get("strike"), "side": r.get("side"), "delta": r.get("delta"),
            "iv": r.get("iv"), "entry": r.get("entry"), "initial_sl": r.get("initial_sl"), "sl": r.get("sl"),
            "sl_moves": _sl_moves_text(r.get("sl_moves")), "target": r.get("target"),
            "exit_price": r.get("exit_price"), "exit_reason": r.get("exit_reason") if closed else "OPEN",
            "stop_kind": r.get("stop_kind"), "lots": r.get("lots"), "qty": r.get("qty"),
            "capital_used": r.get("capital_used"), "size_flag": r.get("size_flag"), "gross": r.get("gross"),
            "charges": r.get("charges"), "net": r.get("net"), "r_multiple": r.get("r_multiple"),
            "return_on_capital": r.get("return_on_capital"), "max_premium": r.get("max_premium"),
            "min_premium": r.get("min_premium"), "max_favourable": r.get("max_favourable"),
            "max_adverse": r.get("max_adverse"), "minutes_held": r.get("minutes_held"),
            "confirmations": r.get("confirmations"), "reasons": " | ".join(r.get("reasons") or []),
            "fut_entry": r.get("fut_entry"), "fut_exit": r.get("fut_exit"),
            "claude_verdict": c.get("verdict") or "off", "claude_confidence": c.get("confidence"),
            "claude_reasoning": c.get("reasoning")}


def skipped_row(r: dict) -> dict:
    c = r.get("claude") or {}
    return {"date": r.get("date"), "time": r.get("time"), "id": r.get("id"), "origin": r.get("origin"),
            "option": r.get("option"), "side": r.get("side"), "strike": r.get("strike"), "reason": r.get("reason"),
            "confirmations": r.get("confirmations"), "claude_verdict": c.get("verdict") or "off"}


# --------------------------------------------------------------------------------------------- numbers
def _num(x) -> float:
    try:
        f = float(x)
        return 0.0 if f != f else f
    except (TypeError, ValueError):
        return 0.0


def _has(x) -> bool:
    try:
        f = float(x)
        return f == f
    except (TypeError, ValueError):
        return False


def outcome(t: dict) -> int:
    v = _num(t.get("net"))
    return (v > 0) - (v < 0)


def _ts(day, hms) -> Optional[datetime]:
    s = str(hms or "")
    if not s or s in ("nan", "None"):
        return None
    try:
        return datetime.fromisoformat(f"{day}T{s if len(s) > 5 else s + ':00'}")
    except ValueError:
        return None


def peak_capital(trades: List[dict]) -> float:
    """Most capital in use at the same time (open trades overlap)."""
    ev = []
    for t in trades:
        cap, t0 = _num(t.get("capital_used")), _ts(t.get("date"), t.get("opened"))
        if not cap or t0 is None:
            continue
        ev.append((t0, 1, cap))
        t1 = _ts(t.get("date"), t.get("closed"))
        if t1 is not None:
            ev.append((t1, 0, -cap))
    run = peak = 0.0
    for _, _, c in sorted(ev, key=lambda e: (e[0], e[1])):
        run += c
        peak = max(peak, run)
    return round(peak, 2)


def rules_only(verdict) -> bool:
    return str(verdict or "off") != "accepted"


def summarize(day: str, trades: List[dict], skips: Optional[List[dict]] = None, views: int = 0) -> dict:
    """The day's numbers from its trade rows (also used for filtered views)."""
    skips = skips or []
    n = len(trades)
    outs = [outcome(t) for t in trades]
    wins, losses = outs.count(1), outs.count(-1)
    exits = {k: 0 for k in EXITS + ("OPEN",)}
    for t in trades:
        k = t.get("exit_reason") or "OPEN"
        exits[k if k in exits else "OPEN"] += 1
    gross = round(sum(_num(t.get("gross")) for t in trades), 2)
    charges = round(sum(_num(t.get("charges")) for t in trades), 2)
    net = round(sum(_num(t.get("net")) for t in trades), 2)
    cap = round(sum(_num(t.get("capital_used")) for t in trades), 2)
    priced = [t for t in trades if _has(t.get("net"))]
    rs = [_num(t["r_multiple"]) for t in trades if _has(t.get("r_multiple"))]
    best = max(priced, key=lambda t: _num(t["net"])) if priced else None
    worst = min(priced, key=lambda t: _num(t["net"])) if priced else None
    pick = lambda t: {"id": t.get("id"), "option": t.get("option"), "net": round(_num(t["net"]), 2)} if t else None
    return {
        "date": day, "trades": n, "wins": wins, "losses": losses,
        "win_pct": round(100 * wins / n, 1) if n else None,
        "ce": sum(1 for t in trades if t.get("side") == "CE"), "pe": sum(1 for t in trades if t.get("side") == "PE"),
        "gross": gross, "charges": charges, "net": net, "capital_deployed": cap,
        "peak_capital": peak_capital(trades), "return_pct": round(100 * net / cap, 2) if cap else None,
        "best_trade": pick(best), "worst_trade": pick(worst),
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None, "exits_by_reason": exits,
        "claude": {"accepted": sum(1 for t in trades if t.get("claude_verdict") == "accepted"),
                   "vetoed": sum(1 for s in skips if (s.get("claude_verdict") or "") == "vetoed"),
                   "rules_only": sum(1 for t in trades if rules_only(t.get("claude_verdict"))), "views": views},
        "skipped": len(skips),
        "origins": {o: sum(1 for t in trades if (t.get("origin") or "LIVE") == o) for o in ("LIVE", "REPLAY")},
    }


def inr(x, dec=0, sign=False) -> str:
    from triggers import inr as _inr
    return _inr(x, dec, sign)


def rs(x, sign=False) -> str:
    if x is None:
        return "-"
    return ("+" if sign and x > 0 else "-" if x < 0 else "") + "₹" + inr(abs(x))


def text_summary(s: dict) -> str:
    try:
        d = datetime.fromisoformat(s["date"]).strftime("%a %d %b %Y")
    except ValueError:
        d = s["date"]
    if not s["trades"]:
        k = s.get("skipped") or 0
        return f"{d}: no trades" + (f" ({k} signal{'' if k == 1 else 's'} skipped)." if k else ".")
    ex = s["exits_by_reason"]
    pl = lambda k, w: f"{k} {w}{'' if k == 1 else 's'}"
    parts = [pl(ex["TARGET"], "target"), pl(ex["STOPPED"], "stop"), pl(ex["SQUARED_OFF"], "square-off")]
    if ex.get("OPEN"):
        parts.append(f"{ex['OPEN']} still open")
    txt = (f"{d}: {pl(s['trades'], 'trade')} ({s['ce']} CE, {s['pe']} PE): " + ", ".join(parts) +
           f". Win rate {s['win_pct']:.0f}%. Capital deployed {rs(s['capital_deployed'])} "
           f"(peak {rs(s['peak_capital'])} at once). Net {rs(s['net'], True)} after {rs(s['charges'])} charges"
           + (f" ({s['return_pct']:+.1f}% on capital)" if s.get("return_pct") is not None else "") + ".")
    if s.get("best_trade") and s["trades"] > 1:
        b, w = s["best_trade"], s["worst_trade"]
        txt += f" Best: {b['option']} {rs(b['net'], True)}; worst: {w['option']} {rs(w['net'], True)}."
    if s.get("avg_r") is not None:
        txt += f" Average {s['avg_r']:+.2f}R."
    c = s["claude"]
    if c["accepted"] or c["vetoed"]:
        txt += f" Claude accepted {c['accepted']}, vetoed {c['vetoed']}."
    if s.get("skipped"):
        txt += f" {pl(s['skipped'], 'signal')} skipped."
    if s.get("origins", {}).get("REPLAY"):
        txt += f" {s['origins']['REPLAY']} rebuilt by a replay (not seen live)."
    return txt


# --------------------------------------------------------------------------------------------- building
def _write(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def _csv_text(fields, rows) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def build_day(hist_root: str, day: str, events: List[Tuple[str, dict]], source: str = "LIVE") -> dict:
    """Write (or rewrite) one day's archive. Returns its summary."""
    if P.before_start(day, os.path.dirname(os.path.abspath(hist_root))):
        raise ValueError(f"{day} is before the history start date: not archived")
    trades = [trade_row(r) for r in final_trades(events)]
    skips = [skipped_row(r) for r in skipped(events)]
    s = summarize(day, trades, skips, len(claude_views(events)))
    s["text"] = text_summary(s)
    s["skipped_list"] = skips
    s.update({"source": source, "source_hash": _hash(events), "events": len(events),
              "built_at": datetime.now().isoformat(timespec="seconds")})
    d = os.path.join(hist_root, day)
    os.makedirs(d, exist_ok=True)
    _write(os.path.join(d, "trades.csv"), _csv_text(TRADE_FIELDS, trades))
    _write(os.path.join(d, "journal.jsonl"), "".join(line + "\n" for line, _ in events))
    _write(os.path.join(d, "summary.json"), json.dumps(s, indent=1))
    return s


def _known_days(p: dict) -> set:
    """Days the desk saw (session folders), so 0-trade days are archived too."""
    out, start = set(), P.start_date(p["data_dir"]) or ""
    try:
        out = {n for n in os.listdir(p["session"]) if re.match(r"^\d{4}-\d{2}-\d{2}$", n)}
    except OSError:
        pass
    return {d for d in out if d >= start}


def finished(day: str, now: datetime) -> bool:
    d = date.fromisoformat(day)
    return d < now.date() or (d == now.date() and now.time() >= DAY_CLOSE)


def ensure_archives(data_dir: str = P.DATA_DIR, source: str = "LIVE", now: Optional[datetime] = None,
                    force_days: Iterable[str] = ()) -> List[str]:
    """Archive every finished day with no archive yet, or whose journal lines changed; force_days even if not
    finished. Returns the days (re)built. Never raises."""
    built = []
    try:
        p = paths(data_dir, source)
        now = now or _now_ist()
        by_day = read_events(p["journal"])
        force = set(force_days)
        for day in sorted(set(by_day) | _known_days(p) | {d for d in force if by_day.get(d)}):
            try:
                if day not in force and not finished(day, now):
                    continue
                if P.before_start(day, data_dir):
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
                print(f"[strategy history] could not archive {day}: {e}")
    except Exception as e:
        print(f"[strategy history] archive check failed: {e}")
    return built


# --------------------------------------------------------------------------------------------- reading
def list_days(data_dir: str, source: str) -> List[str]:
    root, start = paths(data_dir, source)["history"], P.start_date(data_dir) or ""
    try:
        return sorted((d for d in os.listdir(root) if d >= start and
                       os.path.exists(os.path.join(root, d, "summary.json"))), reverse=True)
    except OSError:
        return []


def history_mtime(data_dir: str, source: str) -> float:
    """Changes whenever an archive is (re)built: the page's cache key."""
    root = paths(data_dir, source)["history"]
    days = list_days(data_dir, source)
    m = 0.0
    for d in days:
        try:
            m = max(m, os.path.getmtime(os.path.join(root, d, "summary.json")))
        except OSError:
            pass
    return m + len(days)


def load_summary(data_dir: str, source: str, day: str) -> dict:
    with open(os.path.join(paths(data_dir, source)["history"], day, "summary.json"), encoding="utf-8") as f:
        return json.load(f)


def load_trades(data_dir: str, source: str, day: str) -> List[dict]:
    path = os.path.join(paths(data_dir, source)["history"], day, "trades.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k, v in list(r.items()):
            if v == "" or v is None:
                r[k] = None
            elif k not in TEXT_FIELDS:
                try:
                    r[k] = float(v)
                except ValueError:
                    pass
    return rows


def load_journal_day(data_dir: str, source: str, day: str) -> List[dict]:
    path = os.path.join(paths(data_dir, source)["history"], day, "journal.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def load_all(data_dir: str, source: str) -> dict:
    """{"days": [summary, ...] newest first, "trades": [...]} for the history section."""
    days, trades = [], []
    for d in list_days(data_dir, source):
        try:
            days.append(load_summary(data_dir, source, d))
            trades += load_trades(data_dir, source, d)
        except Exception as e:
            print(f"[strategy history] could not read {d}: {e}")
    return {"days": days, "trades": trades}


def day_candles(data_dir: str, source: str, day: str, session: Optional[str] = None) -> List[dict]:
    """The day's saved 1-min futures candles [{t, o, h, l, c, v, pv}] (session folder), or []."""
    p = paths(data_dir, source)
    folder = os.path.join(p["session"], day)
    if source == "SIM":
        seed = str(session or "").replace("SIM-", "")
        folder = os.path.join(folder, f"seed_{seed}") if seed else folder
    out, seen = [], set()
    try:
        with open(os.path.join(folder, "futures_1m.csv"), newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    t = r["time"][:5]
                    if t in seen:
                        continue
                    seen.add(t)
                    out.append({"t": t, "o": float(r["o"]), "h": float(r["h"]), "l": float(r["l"]),
                                "c": float(r["c"]), "v": float(r.get("volume") or 0), "pv": float(r.get("pv") or 0)})
                except (KeyError, ValueError):
                    continue
    except OSError:
        return []
    return sorted(out, key=lambda c: c["t"])


# --------------------------------------------------------------------------------------------- filters / analysis
def apply_filters(rows: List[dict], start=None, end=None, sides=None, exits=None, verdicts=None,
                  origins=None) -> List[dict]:
    """verdicts: {"accepted", "rules-only"}; exits: exit reasons (OPEN for unfinished)."""
    sides, exits, verdicts, origins = (set(x) if x else None for x in (sides, exits, verdicts, origins))
    out = []
    for r in rows:
        d = str(r.get("date"))
        if (start and d < str(start)) or (end and d > str(end)):
            continue
        if sides is not None and r.get("side") not in sides:
            continue
        if exits is not None and (r.get("exit_reason") or "OPEN") not in exits:
            continue
        if verdicts is not None and ("rules-only" if rules_only(r.get("claude_verdict")) else "accepted") not in verdicts:
            continue
        if origins is not None and (r.get("origin") or "LIVE") not in origins:
            continue
        out.append(r)
    return out


def daily_summaries(days: List[dict], trades: List[dict], start=None, end=None) -> List[dict]:
    """One summary per archived day in the range (0-trade days included) from the (filtered) trades, newest first."""
    by: Dict[str, list] = {}
    for t in trades:
        by.setdefault(str(t["date"]), []).append(t)
    out = []
    for meta in days:
        d = meta["date"]
        if (start and d < str(start)) or (end and d > str(end)):
            continue
        s = summarize(d, by.get(d, []), meta.get("skipped_list") or [], (meta.get("claude") or {}).get("views", 0))
        s["text"] = text_summary(s)
        out.append(s)
    return sorted(out, key=lambda s: s["date"], reverse=True)


def _ordered(trades):
    return sorted(trades, key=lambda t: (str(t.get("date")), str(t.get("opened")), str(t.get("id"))))


def _group(trades, keyfn, order=None) -> List[dict]:
    g: Dict[object, list] = {}
    for t in trades:
        g.setdefault(keyfn(t), []).append(t)
    keys = order if order is not None else sorted(g, key=lambda k: (k is None, str(k)))
    out = []
    for k in keys:
        ts = g.get(k, [])
        if not ts and order is None:
            continue
        n = len(ts)
        w = sum(1 for t in ts if outcome(t) > 0)
        rs_ = [_num(t["r_multiple"]) for t in ts if _has(t.get("r_multiple"))]
        net = round(sum(_num(t.get("net")) for t in ts), 2)
        out.append({"key": k, "trades": n, "wins": w, "losses": sum(1 for t in ts if outcome(t) < 0),
                    "win_pct": round(100 * w / n, 1) if n else None, "net": net,
                    "avg_net": round(net / n, 2) if n else None, "avg_r": round(sum(rs_) / len(rs_), 2) if rs_ else None})
    return out


def streaks(trades) -> Tuple[int, int]:
    """(longest winning streak, longest losing streak), trade by trade in time order."""
    bw = bl = w = l = 0
    for t in _ordered(trades):
        o = outcome(t)
        w, l = (w + 1, 0) if o > 0 else (0, l + 1) if o < 0 else (0, 0)
        bw, bl = max(bw, w), max(bl, l)
    return bw, bl


def equity(trades) -> List[dict]:
    """Trade-by-trade cumulative net and drawdown from the running peak (peak starts at 0)."""
    run = peak = 0.0
    out = []
    for t in _ordered(trades):
        run += _num(t.get("net"))
        peak = max(peak, run)
        out.append({"date": t.get("date"), "time": t.get("closed") or t.get("opened"), "id": t.get("id"),
                    "option": t.get("option"), "net": round(_num(t.get("net")), 2), "cum": round(run, 2),
                    "dd": round(run - peak, 2)})
    return out


def analytics(trades: List[dict], summaries: Optional[List[dict]] = None) -> dict:
    """Range analytics: totals, win rate, average win / loss, profit factor, expectancy (Rs and R), max drawdown,
    streaks, and results by side, exit reason, entry hour, confirmations and Claude verdict."""
    n = len(trades)
    nets = [_num(t.get("net")) for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    rs_ = [_num(t["r_multiple"]) for t in trades if _has(t.get("r_multiple"))]
    gw, gl = sum(wins), -sum(losses)
    eq = equity(trades)
    sw, sl = streaks(trades)
    summaries = summaries or []
    traded = [s for s in summaries if s["trades"]]
    cap = sum(_num(t.get("capital_used")) for t in trades)
    hour = lambda t: str(t.get("opened") or "")[:2] + ":00" if t.get("opened") else None
    return {
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_pct": round(100 * len(wins) / n, 1) if n else None,
        "gross": round(sum(_num(t.get("gross")) for t in trades), 2),
        "charges": round(sum(_num(t.get("charges")) for t in trades), 2),
        "net": round(sum(nets), 2), "capital_deployed": round(cap, 2),
        "return_pct": round(100 * sum(nets) / cap, 2) if cap else None,
        "avg_win": round(gw / len(wins), 2) if wins else None,
        "avg_loss": round(-gl / len(losses), 2) if losses else None,
        "profit_factor": round(gw / gl, 2) if gl else (None if not gw else float("inf")),
        "expectancy": round(sum(nets) / n, 2) if n else None,
        "expectancy_r": round(sum(rs_) / len(rs_), 2) if rs_ else None,
        "max_drawdown": min((e["dd"] for e in eq), default=0.0),
        "longest_win_streak": sw, "longest_loss_streak": sl,
        "best_day": max(traded, key=lambda s: s["net"]) if traded else None,
        "worst_day": min(traded, key=lambda s: s["net"]) if traded else None,
        "days": len(summaries), "equity": eq,
        "by_side": _group(trades, lambda t: t.get("side"), ["CE", "PE"]),
        "by_exit": _group(trades, lambda t: t.get("exit_reason") or "OPEN", list(EXITS) + ["OPEN"]),
        "by_hour": _group(trades, hour),
        "by_confirmations": _group(trades, lambda t: None if t.get("confirmations") is None
                                   else int(_num(t["confirmations"]))),
        "by_claude": _group(trades, lambda t: "rules-only" if rules_only(t.get("claude_verdict")) else "accepted",
                            ["accepted", "rules-only"]),
    }


def daily_table_row(s: dict) -> dict:
    ex = s["exits_by_reason"]
    return {"Date": s["date"], "Trades": s["trades"], "Wins": s["wins"], "Losses": s["losses"],
            "Win %": s["win_pct"], "CE": s["ce"], "PE": s["pe"], "Targets": ex["TARGET"], "Stops": ex["STOPPED"],
            "Square-offs": ex["SQUARED_OFF"], "Capital deployed": s["capital_deployed"],
            "Peak capital": s["peak_capital"], "Gross P&L": s["gross"], "Charges": s["charges"], "Net P&L": s["net"],
            "Return %": s["return_pct"], "Average R": s["avg_r"], "Claude accepted": s["claude"]["accepted"],
            "Claude vetoed": s["claude"]["vetoed"], "Skipped": s.get("skipped", 0)}


def totals_row(summaries: List[dict]) -> dict:
    n = sum(s["trades"] for s in summaries)
    w = sum(s["wins"] for s in summaries)
    net = round(sum(s["net"] for s in summaries), 2)
    cap = round(sum(s["capital_deployed"] for s in summaries), 2)
    sm = lambda f: sum(f(s) for s in summaries)
    return {"Date": f"TOTAL ({len(summaries)} days)", "Trades": n, "Wins": w, "Losses": sm(lambda s: s["losses"]),
            "Win %": round(100 * w / n, 1) if n else None, "CE": sm(lambda s: s["ce"]), "PE": sm(lambda s: s["pe"]),
            "Targets": sm(lambda s: s["exits_by_reason"]["TARGET"]),
            "Stops": sm(lambda s: s["exits_by_reason"]["STOPPED"]),
            "Square-offs": sm(lambda s: s["exits_by_reason"]["SQUARED_OFF"]), "Capital deployed": cap,
            "Peak capital": max((s["peak_capital"] for s in summaries), default=0.0),
            "Gross P&L": round(sm(lambda s: s["gross"]), 2), "Charges": round(sm(lambda s: s["charges"]), 2),
            "Net P&L": net, "Return %": round(100 * net / cap, 2) if cap else None, "Average R": None,
            "Claude accepted": sm(lambda s: s["claude"]["accepted"]),
            "Claude vetoed": sm(lambda s: s["claude"]["vetoed"]), "Skipped": sm(lambda s: s.get("skipped", 0))}


# --------------------------------------------------------------------------------------------- downloads
def _df(rows, fields=None):
    import pandas as pd
    df = pd.DataFrame(rows, columns=fields) if fields else pd.DataFrame(rows)
    return df.rename(columns=LABELS)


def _xlsx(sheets) -> bytes:
    import history_store as HS                  # the same openpyxl formatting as the Trade Triggers history
    return HS._xlsx(sheets)


def _group_df(rows, name):
    import pandas as pd
    return pd.DataFrame([{name: r["key"], "Trades": r["trades"], "Wins": r["wins"], "Losses": r["losses"],
                          "Win %": r["win_pct"], "Net P&L": r["net"], "Average net": r["avg_net"],
                          "Average R": r["avg_r"]} for r in rows])


def day_excel(data_dir: str, source: str, day: str) -> bytes:
    """Nifty_engineA_<date>.xlsx: Summary, Trades, Skipped, Raw journal."""
    import pandas as pd
    s = load_summary(data_dir, source, day)
    ex = s["exits_by_reason"]
    kv = [("Date", s["date"]), ("Source", source), ("Trades", s["trades"]), ("Wins (net > 0)", s["wins"]),
          ("Losses (net < 0)", s["losses"]), ("Win %", s["win_pct"]), ("CE", s["ce"]), ("PE", s["pe"]),
          ("Capital deployed", s["capital_deployed"]), ("Peak capital", s["peak_capital"]),
          ("Gross P&L", s["gross"]), ("Charges", s["charges"]), ("Net P&L", s["net"]),
          ("Return on capital %", s["return_pct"]), ("Average R", s["avg_r"]),
          ("Exits: TARGET", ex["TARGET"]), ("Exits: STOPPED", ex["STOPPED"]),
          ("Exits: SQUARED_OFF", ex["SQUARED_OFF"]), ("Still open", ex.get("OPEN", 0)),
          ("Claude accepted", s["claude"]["accepted"]), ("Claude vetoed", s["claude"]["vetoed"]),
          ("Skipped signals", s.get("skipped", 0)), ("Summary", s.get("text"))]
    raw = load_journal_day(data_dir, source, day)
    raw_df = pd.DataFrame([{k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in r.items()}
                           for r in raw])
    return _xlsx([("Summary", pd.DataFrame(kv, columns=["Item", "Value"])),
                  ("Trades", _df(load_trades(data_dir, source, day), TRADE_FIELDS)),
                  ("Skipped", pd.DataFrame(s.get("skipped_list") or [])),
                  ("Raw journal", raw_df)])


def range_excel(summaries: List[dict], trades: List[dict]) -> bytes:
    """Nifty_engineA_history_<from>to<to>.xlsx from already-filtered data."""
    import pandas as pd
    summ = sorted(summaries, key=lambda s: s["date"], reverse=True)
    a = analytics(trades, summ)
    kv = [("Trades", a["trades"]), ("Win %", a["win_pct"]), ("Net P&L", a["net"]), ("Charges", a["charges"]),
          ("Average win", a["avg_win"]), ("Average loss", a["avg_loss"]),
          ("Profit factor", a["profit_factor"] if a["profit_factor"] != float("inf") else "no losses"),
          ("Expectancy per trade", a["expectancy"]), ("Expectancy (R)", a["expectancy_r"]),
          ("Max drawdown", a["max_drawdown"]), ("Longest win streak", a["longest_win_streak"]),
          ("Longest loss streak", a["longest_loss_streak"])]
    daily = pd.DataFrame([daily_table_row(s) for s in summ] + ([totals_row(summ)] if summ else []))
    return _xlsx([("Analysis", pd.DataFrame(kv, columns=["Item", "Value"])), ("Daily summary", daily),
                  ("All trades", _df(trades, TRADE_FIELDS)),
                  ("By side", _group_df(a["by_side"], "Side")), ("By exit reason", _group_df(a["by_exit"], "Exit")),
                  ("By entry hour", _group_df(a["by_hour"], "Hour")),
                  ("By confirmations", _group_df(a["by_confirmations"], "Confirmations")),
                  ("Claude vs rules", _group_df(a["by_claude"], "Claude")),
                  ("Equity curve", pd.DataFrame(a["equity"]))])


def trades_csv(trades: List[dict]) -> bytes:
    return _csv_text(TRADE_FIELDS, trades).encode("utf-8-sig")


def file_names(source: str, day=None, start=None, end=None) -> dict:
    sfx = SOURCES[source]["suffix"]
    return {"day": f"Nifty_engineA_{day}{sfx}.xlsx", "range": f"Nifty_engineA_history_{start}to{end}{sfx}.xlsx",
            "csv": f"Nifty_engineA_trades_{start}to{end}{sfx}.csv"}
