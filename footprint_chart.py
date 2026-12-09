"""Data for the "Volume Footprint" tab: today's Nifty futures order flow, regrouped and packed small for the browser.

build(state, tf, row, ratio) returns a compact, JSON-ready dict (column arrays, rounded numbers). The browser
(footprint_view.py) turns it into Plotly traces and redraws in place, so display options (cell text, colours,
overlays) never need a new request: only timeframe, row size and imbalance ratio do.

Today only: bars of the state's session day (India date), 09:15-15:30. Bars of another day are dropped.
Estimated bars (rebuilt from 1-min candles by the resume catch-up) keep est=1 so the chart can grey / hatch them.

Row size: the collector buckets volume in 5-point levels (orderflow.OrderFlow(bucket_points=5)). Rows of 10 / 20 /
25 points are sums of those 5-point levels. Finer rows (1-2 points) would need orderflow.py's bucket_points changed
(and the footprint CSVs would then hold the finer levels).
"""
import json
import math
import time
from typing import Dict, List, Optional

from orderflow import FlowBar, OrderFlow

BASE_ROW = 5.0
TFS = (1, 2, 3, 5, 10, 15, 30)
ROWS = (5, 10, 20, 25)
OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30


def _mins(t):
    h, m = map(int, str(t)[:5].split(":"))
    return h * 60 + m


def _hhmm(x):
    return f"{x // 60:02d}:{x % 60:02d}"


def bucket_time(t, tf):
    """Start of the tf-minute bar holding minute t ("HH:MM"), anchored at 09:15."""
    x = _mins(t)
    return _hhmm(OPEN_MIN + ((x - OPEN_MIN) // tf) * tf)


def row_of(price, row):
    """The row (lower edge, in points) a 5-point level belongs to. Rows 5/10/20/25 all contain whole 5-point levels."""
    return math.floor(float(price) / row + 1e-9) * row


def rebucket(levels, row):
    """{price: [buy, sell]} at 5-point levels -> the same volume in rows of `row` points (totals unchanged)."""
    if row == BASE_ROW:
        return {float(p): [v[0], v[1]] for p, v in levels.items()}
    out: Dict[float, List[float]] = {}
    for p, (bv, sv) in levels.items():
        c = out.setdefault(float(row_of(p, row)), [0.0, 0.0])
        c[0] += bv
        c[1] += sv
    return out


def today_bars(s, day=None):
    """The state's flow bars of the session day only (a bar tagged with another day is excluded), 09:15-15:30."""
    day = day or str((s or {}).get("time_ist") or "")[:10]
    out = []
    for b in ((s or {}).get("flow") or {}).get("bars") or []:
        if b.get("d") and day and b["d"] != day:
            continue
        if not (OPEN_MIN <= _mins(b["t"]) <= CLOSE_MIN):
            continue
        out.append(b)
    return out


def regroup(bars, tf):
    """1-minute state bars -> tf-minute bars: OHLC, buy/sell/delta summed, levels summed, CVD of the last minute,
    est if any minute was estimated, f if the forming minute is inside."""
    out: Dict[str, dict] = {}
    for b in bars:
        key = bucket_time(b["t"], tf)
        o = out.get(key)
        if o is None:
            o = out[key] = dict(t=key, o=b["o"], h=b["h"], l=b["l"], c=b["c"], buy=0.0, sell=0.0, cvd=b.get("cvd", 0),
                                levels={}, est=False, f=False, n=0)
        o["h"], o["l"], o["c"] = max(o["h"], b["h"]), min(o["l"], b["l"]), b["c"]
        o["buy"] += b.get("buy") or 0
        o["sell"] += b.get("sell") or 0
        o["cvd"] = b.get("cvd", o["cvd"])
        o["est"] = o["est"] or bool(b.get("est"))
        o["f"] = o["f"] or bool(b.get("f"))
        o["n"] += 1
        for p, (bv, sv) in (b.get("levels") or {}).items():
            c = o["levels"].setdefault(float(p), [0.0, 0.0])
            c[0] += bv
            c[1] += sv
    res = sorted(out.values(), key=lambda o: o["t"])
    for o in res:
        o["delta"] = o["buy"] - o["sell"]
    return res


def _flowbar(b, levels):
    return FlowBar(b["t"], b["o"], b["h"], b["l"], b["c"], buy=b["buy"], sell=b["sell"], levels=levels,
                   cvd_end=b["cvd"], estimated=b["est"])


def stacked_runs(prices, row, min_run=3):
    """Runs of >= min_run consecutive rows (prices sorted ascending) -> [(low, high), ...]."""
    runs, start, prev = [], None, None
    for p in sorted(prices):
        if prev is not None and abs(p - prev - row) < 1e-6:
            prev = p
            continue
        if start is not None and round((prev - start) / row) + 1 >= min_run:
            runs.append((start, prev))
        start = prev = p
    if start is not None and round((prev - start) / row) + 1 >= min_run:
        runs.append((start, prev))
    return runs


def flags(bars, row, ratio):
    """Per regrouped bar: (levels at `row`, buy-imbalance rows, sell-imbalance rows, stacked runs, absorption).
    Same rules as orderflow.OrderFlow (imbalance = one side >= ratio x the other at a level; absorption = heavy
    volume, small body, price against the delta), applied to the regrouped bars."""
    of = OrderFlow(bucket_points=row, imbalance_ratio=ratio, log_dir="")
    out = []
    for i, b in enumerate(bars):
        lv = rebucket(b["levels"], row)
        fb = _flowbar(b, lv)
        bi, si = of.stacked_imbalances(fb)
        prev = bars[max(0, i - 20):i]
        avg = sum(p["buy"] + p["sell"] for p in prev) / len(prev) if prev else 0
        ab = of.absorption(fb, avg) if not b["est"] else None
        out.append((lv, bi, si, {"buy": stacked_runs(bi, row), "sell": stacked_runs(si, row)}, ab))
    return out


def _vwap_by_bar(s, bars, tf, day):
    """Session VWAP (futures, 1-min typical price x volume) at the end of each regrouped bar."""
    cum_pv = cum_v = 0.0
    at = {}
    for c in (s.get("candles") or []):
        if not (OPEN_MIN <= _mins(c["t"]) <= CLOSE_MIN):
            continue
        v = c.get("v") or 0
        if v <= 0:
            continue
        cum_pv += (c["h"] + c["l"] + c["c"]) / 3 * v
        cum_v += v
        at[bucket_time(c["t"], tf)] = cum_pv / cum_v
    return [round(at[b["t"]], 2) if b["t"] in at else None for b in bars]


def _profile(bars, row):
    prof: Dict[float, List[float]] = {}
    for b in bars:
        for p, (bv, sv) in rebucket(b["levels"], row).items():
            c = prof.setdefault(p, [0.0, 0.0])
            c[0] += bv
            c[1] += sv
    return prof


def value_area(prof, pct=0.70):
    """Session POC / VAH / VAL of a {price: [buy, sell]} profile (same method as OrderFlow.value_area)."""
    if not prof:
        return None
    tot = {p: v[0] + v[1] for p, v in prof.items()}
    prices = sorted(tot)
    poc = max(tot, key=tot.get)
    total, i = sum(tot.values()), prices.index(poc)
    lo = hi = i
    inside = tot[poc]
    while inside < pct * total and (lo > 0 or hi < len(prices) - 1):
        up = tot[prices[hi + 1]] if hi < len(prices) - 1 else -1
        dn = tot[prices[lo - 1]] if lo > 0 else -1
        if up >= dn:
            hi += 1
            inside += up
        else:
            lo -= 1
            inside += dn
    return {"poc": poc, "val": prices[lo], "vah": prices[hi]}


def _trades(s, day, tf, index):
    """Today's real paper trades (not skipped / shadow) as entry and exit marks on the regrouped bars."""
    out = []
    for g in ((s.get("triggers") or {}).get("signals") or []):
        if g.get("status") not in ("ACTIVE", "T1_HIT", "EXITED") or g.get("shadow"):
            continue
        for kind, ts, px in (("entry", g.get("created"), g.get("fut_entry")), ("exit", g.get("exit_time"), g.get("exit_fut"))):
            if not ts or px is None or (len(str(ts)) > 10 and str(ts)[:10] != day):
                continue
            hm = str(ts)[11:16] if len(str(ts)) > 10 else str(ts)[:5]
            i = index.get(bucket_time(hm, tf))
            if i is None:
                continue
            out.append({"i": i, "kind": kind, "px": round(float(px), 2), "dir": g.get("direction"), "t": hm,
                        "strategy": g.get("strategy"), "option": g.get("option"),
                        "reason": g.get("exit_reason") if kind == "exit" else None,
                        "net": g.get("net_pnl") if kind == "exit" else None})
    return out


def market_closed(s, today=None):
    """True after hours / on a closed day: the state is the last session's (rebuilt) day, not a live one."""
    src = str(s.get("source") or "").lower()
    if "closed" in src:
        return True
    ts = str(s.get("time_ist") or "")
    if len(ts) >= 16 and not (OPEN_MIN <= _mins(ts[11:16]) < CLOSE_MIN):
        return True
    if today and not src.startswith("sim") and ts[:10] and ts[:10] != str(today):
        return True
    return False


def build(s, tf=5, row=5, ratio=3.0, frm=None, to=None, today=None) -> dict:
    """The footprint payload for today's bars at timeframe tf (minutes) and rows of `row` points."""
    t0 = time.perf_counter()
    tf = int(tf) if int(tf) in TFS else 5
    row = float(row) if int(float(row)) in ROWS else BASE_ROW
    ratio = float(ratio) if float(ratio) in (2.0, 3.0, 4.0) else 3.0
    day = str(s.get("time_ist") or "")[:10]
    one = today_bars(s, day)
    if frm:
        one = [b for b in one if b["t"] >= frm]
    if to:
        one = [b for b in one if b["t"] <= to]
    bars = regroup(one, tf)
    fl = flags(bars, row, ratio)
    index = {b["t"]: i for i, b in enumerate(bars)}
    cells = {"i": [], "y": [], "b": [], "s": [], "imb": [], "stk": []}
    poc, absb = [], []
    for i, (b, (lv, bi, si, runs, ab)) in enumerate(zip(bars, fl)):
        inrun = set()
        for side, sign in (("buy", 1), ("sell", -1)):
            for lo, hi in runs[side]:
                p = lo
                while p <= hi + 1e-6:
                    inrun.add((round(p, 2), sign))
                    p += row
        bset, sset = set(bi), set(si)
        for p in sorted(lv):
            bv, sv = lv[p]
            if bv + sv <= 0:
                continue
            # an estimated bar puts all its volume at the close: an "imbalance" there means nothing
            imb = 0 if b["est"] else 1 if p in bset else -1 if p in sset else 0
            cells["i"].append(i)
            cells["y"].append(round(p, 2))
            cells["b"].append(int(round(bv)))
            cells["s"].append(int(round(sv)))
            cells["imb"].append(imb)
            cells["stk"].append(1 if imb and (round(p, 2), imb) in inrun else 0)
        poc.append(round(max(lv, key=lambda p: sum(lv[p])), 2) if lv else None)
        absb.append({"BUY_ABSORPTION": "B", "SELL_ABSORPTION": "S"}.get(ab, ""))
    prof = _profile(bars, row)
    ps = sorted(prof)
    va = value_area(prof)
    forming = next((i for i, b in enumerate(bars) if b["f"]), -1)
    return {
        "status": "ok", "day": day, "time": str(s.get("time_ist") or "")[11:19], "source": s.get("source"),
        "closed": market_closed(s, today), "tf": tf, "row": row, "base_row": BASE_ROW, "ratio": ratio,
        "bars": {"t": [b["t"] for b in bars], "o": [round(b["o"], 2) for b in bars],
                 "h": [round(b["h"], 2) for b in bars], "l": [round(b["l"], 2) for b in bars],
                 "c": [round(b["c"], 2) for b in bars], "buy": [int(round(b["buy"])) for b in bars],
                 "sell": [int(round(b["sell"])) for b in bars], "cvd": [int(round(b["cvd"] or 0)) for b in bars],
                 "est": [1 if b["est"] else 0 for b in bars], "poc": poc, "abs": absb,
                 "vwap": _vwap_by_bar(s, bars, tf, day)},
        "forming": forming,
        "cells": cells,
        "profile": {"y": [round(p, 2) for p in ps], "b": [int(round(prof[p][0])) for p in ps],
                    "s": [int(round(prof[p][1])) for p in ps]},
        "va": va,
        "trades": _trades(s, day, tf, index),
        "build_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


# ------------------------------------------------------------------------------------------------ endpoint
_cache: Dict[tuple, bytes] = {}
_cache_state: list = [None]          # the state object the cache was built from (kept alive, so no id reuse)


def debug_info(s, origin=None, status=None) -> dict:
    """The panel's small debug line: who serves the data, source, futures instrument, ticks, last tick, candles."""
    s = s or {}
    d = s.get("desk") or {}
    tr = s.get("triggers") or {}
    contract = tr.get("contract") if isinstance(tr, dict) else None
    bars = ((s.get("flow") or {}).get("bars")) or []
    return {"origin": origin, "status": status or d.get("status"), "source": s.get("source"),
            "instrument": d.get("instrument") or ((contract or {}).get("name") if isinstance(contract, dict) else None),
            "ticks": d.get("polls"), "last_tick": str(s.get("time_ist") or "")[11:19] or None,
            "candles": len(s.get("candles") or []), "flow_bars": len(bars),
            "estimated": sum(1 for b in bars if b.get("est"))}


def payload(s, q, running=True, today=None, origin=None, status=None) -> bytes:
    """Body of /footprint.json: {"status": "stopped" | "waiting" | "ok", ..., "debug": {...}}.
    Cached per (state, tf, row, ratio, from, to): rebuilt only when a new poll arrives."""
    if not running:
        return json.dumps({"status": "stopped", "debug": debug_info(s, origin, status or "stopped")}).encode("utf-8")
    if not s:
        return json.dumps({"status": "waiting", "debug": debug_info(None, origin, status)}).encode("utf-8")
    key = (q.get("tf", "5"), q.get("row", "5"), q.get("ratio", "3"), q.get("from") or "", q.get("to") or "")
    if _cache_state[0] is not s:
        _cache.clear()
        _cache_state[0] = s
    body = _cache.get(key)
    if body is None:
        d = build(s, int(key[0]), float(key[1]), float(key[2]), key[3] or None, key[4] or None, today=today)
        if not d["bars"]["t"]:
            d = {"status": "waiting", "day": d["day"], "closed": d["closed"]}
        d["debug"] = debug_info(s, origin, status)
        body = json.dumps(d, separators=(",", ":")).encode("utf-8")
        if len(_cache) > 40:
            _cache.clear()
        _cache[key] = body
    return body


# ------------------------------------------------------------------------------------------------ last session
_saved: dict = {"key": None, "state": None}


def saved_state(data_dir=None, day=None) -> Optional[dict]:
    """Cached on the files' modification times (the same object while nothing changes, so payload caches too)."""
    import os
    import candle_chart as CC
    import paths as P
    data_dir = data_dir or P.DATA_DIR
    day = day or CC.last_session_day(data_dir)
    if not day:
        return None
    files = [os.path.join(data_dir, "session", day, "futures_1m.csv"), os.path.join(data_dir, f"footprint_{day}.csv"),
             os.path.join(data_dir, "history", day, "signals.jsonl"), os.path.join(data_dir, "trade_triggers.jsonl")]
    key = (data_dir, day) + tuple(os.path.getmtime(f) if os.path.exists(f) else 0 for f in files)
    if _saved["key"] != key:
        _saved.update(key=key, state=_load_saved(data_dir, day))
    return _saved["state"]


def _load_saved(data_dir, day) -> Optional[dict]:
    """A state-like dict of the newest saved LIVE session (desk stopped / market closed), or None:
    1-min futures candles (data/session/<day>/futures_1m.csv), footprint bars (data/footprint_<day>.csv) and that
    day's Trade Triggers records (entries / exits). source says "closed", so market_closed() is True."""
    import os
    import history_store as HS
    import strategy_history as SH
    from orderflow import load_footprint_csv
    candles = SH.day_candles(data_dir, "LIVE", day)
    fp = load_footprint_csv(os.path.join(data_dir, f"footprint_{day}.csv"))
    bars = [{"t": b.start, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "buy": round(b.buy), "sell": round(b.sell),
             "delta": round(b.buy - b.sell), "cvd": round(b.cvd_end), "est": bool(b.estimated), "d": day, "f": False,
             "levels": {str(p): [round(v[0]), round(v[1])] for p, v in b.levels.items()}}
            for b in sorted(fp.values(), key=lambda b: b.start)]
    if not candles and not bars:
        return None
    try:
        signals = HS.load_records(data_dir, "LIVE", day) or HS.final_states(
            HS.read_events(HS.paths(data_dir, "LIVE")["journal"]).get(day, []))
    except Exception:
        signals = []
    return {"time_ist": f"{day} 15:30:00", "session_date": day, "source": f"Upstox (last session {day}, closed)",
            "candles": candles, "flow": {"bars": bars}, "triggers": {"signals": signals}}
