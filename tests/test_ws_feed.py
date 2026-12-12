"""Upstox Market Data Feed V3 WebSocket (ws_feed.py) and the tick order flow (orderflow.OrderFlow.on_tick):
  * protobuf decoding of feed messages: built from the official .proto here, plus the real messages the first live
    run saves to tests/fixtures/upstox_v3/live_*.bin (those tests skip until then);
  * order-flow classification on a synthetic tick stream: buys at the ask, sells at the bid, in-between ticks
    (tick rule), a cumulative-volume reset at day start; bars marked source "ws"; no double counting by on_event;
  * re-centring: spot moves 3 strikes -> the right keys are subscribed / unsubscribed on the same socket;
  * reliability with a fake socket: backoff + re-authorize on every reconnect, 401 stops retrying, clean shutdown;
  * stale feed -> REST fallback -> recovery back to the WebSocket, through the collector's live loop;
  * tick files (parquet) and the event dict (same keys as the REST poll);
  * a full Simulator day still produces the recorded trades (the engines are unchanged).
Run:  python -m pytest tests/test_ws_feed.py -q"""
import glob
import json
import os
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import collector as C
import feeds
import orderflow as OF
import ws_feed as W
from config import Config, StrategyConfig
from strategy import LiveStrategy
from alerts import Alerter

pb = W._pb()
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "upstox_v3")
FUT, IDX = "NSE_FO|FUTKEY", "NSE_INDEX|Nifty 50"
STEP = 50
STRIKES = list(range(25000, 27001, STEP))
OPT_KEYS = {(k, s): f"NSE_FO|{k}{s}" for k in STRIKES for s in ("CE", "PE")}
DAY = date(2026, 12, 10)


def ms(dt):
    return int(dt.replace(tzinfo=feeds.IST).timestamp() * 1000)


# ================================================================================================ fixtures
def fut_feed(ltp, vtt, bid, ask, t, ltq=75, tbq=1_200_000, tsq=900_000, oi=1.5e7):
    f = pb.Feed()
    m = f.fullFeed.marketFF
    m.ltpc.ltp, m.ltpc.ltt, m.ltpc.ltq, m.ltpc.cp = ltp, ms(t), ltq, 26_000.0
    for i in range(5):
        q = m.marketLevel.bidAskQuote.add()
        q.bidP, q.bidQ, q.askP, q.askQ = bid - i * 0.1, 1000 + i, ask + i * 0.1, 900 + i
    m.vtt, m.oi, m.atp, m.tbq, m.tsq = vtt, oi, ltp - 3, tbq, tsq
    f.requestMode = pb.RequestMode.Value("full_d5")
    return f


def opt_feed(ltp, t, vtt=50_000, oi=2e6):
    f = pb.Feed()
    m = f.fullFeed.marketFF
    m.ltpc.ltp, m.ltpc.ltt, m.ltpc.ltq, m.ltpc.cp = ltp, ms(t), 75, ltp + 5
    q = m.marketLevel.bidAskQuote.add()
    q.bidP, q.bidQ, q.askP, q.askQ = ltp - 0.5, 300, ltp + 0.5, 450
    m.optionGreeks.delta, m.optionGreeks.theta = 0.52, -11.2
    m.optionGreeks.gamma, m.optionGreeks.vega = 0.0011, 9.8
    m.vtt, m.oi, m.iv = vtt, oi, 13.4
    return f


def idx_feed(ltp, t):
    f = pb.Feed()
    f.ltpc.ltp, f.ltpc.ltt, f.ltpc.cp = ltp, ms(t), 25_950.0
    f.requestMode = pb.RequestMode.Value("ltpc")
    return f


def message(feeds_by_key, t, kind="live_feed"):
    r = pb.FeedResponse()
    r.type = pb.Type.Value(kind)
    r.currentTs = ms(t)
    for k, f in feeds_by_key.items():
        r.feeds[k].CopyFrom(f)
    return r.SerializeToString()


T0 = datetime(2026, 12, 10, 9, 20, 0)


# ================================================================================================ decoding
def test_decode_futures_option_and_index_from_the_proto():
    buf = message({FUT: fut_feed(26_010.5, 123_450, 26_010.0, 26_010.5, T0),
                   "NSE_FO|26000CE": opt_feed(140.0, T0), IDX: idx_feed(25_960.2, T0)}, T0 + timedelta(seconds=1))
    resp = W.decode(buf)
    assert set(resp.feeds) == {FUT, "NSE_FO|26000CE", IDX}
    f = W.parse_feed(resp.feeds[FUT], W.ist(resp.currentTs))
    assert f["mode"] == "full" and f["ltp"] == 26_010.5 and f["vtt"] == 123_450 and f["ltq"] == 75
    assert f["ltt"] == T0 and f["feed_ts"] == T0 + timedelta(seconds=1)          # IST, naive
    assert (f["bid"], f["ask"], f["bid_qty"], f["ask_qty"]) == (26_010.0, 26_010.5, 1000, 900)
    assert len(f["depth"]["buy"]) == 5 and f["depth"]["sell"][4]["quantity"] == 904
    assert (f["tbq"], f["tsq"], f["oi"]) == (1_200_000, 900_000, 1.5e7)
    o = W.parse_feed(resp.feeds["NSE_FO|26000CE"])
    assert (o["delta"], o["theta"], o["iv"], o["oi"], o["cp"]) == (0.52, -11.2, 13.4, 2e6, 145.0)
    i = W.parse_feed(resp.feeds[IDX])
    assert i["mode"] == "ltpc" and i["ltp"] == 25_960.2 and i["depth"] is None
    names = W.field_names(resp.feeds["NSE_FO|26000CE"])
    assert names.startswith("fullFeed.marketFF") and "optionGreeks" in names and "bidAskQuote[1]" in names


def test_proto_absent_numbers_read_as_none():
    f = pb.Feed()
    f.fullFeed.marketFF.ltpc.ltp = 100.0
    q = W.parse_feed(f)
    assert q["ltp"] == 100.0 and q["vtt"] is None and q["oi"] is None and q["bid"] is None and q["delta"] is None


LIVE = sorted(glob.glob(os.path.join(FIX, "live_*.bin")))


@pytest.mark.skipif(not LIVE, reason="no real messages recorded yet (the first live run saves them)")
@pytest.mark.parametrize("path", LIVE, ids=[os.path.basename(p) for p in LIVE])
def test_decode_recorded_live_messages(path):
    with open(path, "rb") as f:
        resp = W.decode(f.read())
    assert resp.feeds
    for key, feed in resp.feeds.items():
        q = W.parse_feed(feed, W.ist(resp.currentTs))
        assert q["mode"] in ("full", "ltpc", "full_index", "option_greeks") and q["ltp"]
        assert q["feed_ts"] is None or q["feed_ts"].year >= 2025


# ================================================================================================ order flow
def T(sec):
    return T0 + timedelta(seconds=sec)


def test_tick_classification_buys_at_ask_sells_at_bid_and_tick_rule():
    of = OF.OrderFlow(bucket_points=5.0, log_dir="")
    of.set_tick_mode(True)
    of.on_tick(T(0), 26_000.0, 10_000, bid=25_999.5, ask=26_000.0)         # baseline: no volume
    of.on_tick(T(1), 26_000.0, 10_075, bid=25_999.5, ask=26_000.0)         # at the previous ask -> BUY 75
    of.on_tick(T(2), 25_999.5, 10_225, bid=25_999.0, ask=25_999.5)         # at the previous bid -> SELL 150
    of.on_tick(T(3), 25_999.3, 10_225, bid=25_999.0, ask=25_999.6)         # no volume change: book update only
    of.on_tick(T(4), 25_999.3, 10_300, bid=25_999.0, ask=25_999.6)         # inside, unchanged price -> last side (SELL)
    of.on_tick(T(5), 25_999.4, 10_330, bid=25_999.0, ask=25_999.6)         # inside, up-tick -> BUY 30
    of.on_tick(T(6), 25_999.2, 10_350, bid=25_999.0, ask=25_999.6)         # inside, down-tick -> SELL 20
    of.on_tick(T(7), 25_999.2, 10_340, bid=25_999.0, ask=25_999.6)         # cumulative went DOWN: ignored
    of.on_tick(T(8), 25_999.2, 10_350, bid=25_999.0, ask=25_999.6)         # back to 10350: still nothing new
    b = of.cur
    assert b.source == "ws"
    assert b.buy == 75 + 30 and b.sell == 150 + 75 + 20
    assert of.cvd == b.buy - b.sell and of.ticks == 9


def test_volume_reset_at_day_start_and_minute_bars():
    of = OF.OrderFlow(bucket_points=5.0, log_dir="")
    of.set_tick_mode(True)
    of.on_tick(T(0), 26_000.0, 9_900_000, 25_999.5, 26_000.0)             # yesterday's total still in the feed
    of.on_tick(T(1), 26_000.0, 0, 25_999.5, 26_000.0)                      # day starts: reset, not -9.9M
    of.on_tick(T(2), 26_000.0, 150, 25_999.5, 26_000.0)                    # 150 at the ask -> BUY
    assert of.cur.buy == 150 and of.cur.sell == 0
    closed = of.on_tick(T(61), 26_010.0, 400, 26_009.5, 26_010.0)          # next minute: the 09:20 bar closes
    assert closed is not None and closed.start == "09:20" and closed.cvd_end == 150 and closed.source == "ws"
    assert of.cur.start == "09:21" and of.cur.buy == 250                   # 26010 >= previous ask 26000 -> BUY
    late = of.on_tick(T(59), 26_009.0, 420, 26_008.5, 26_009.0)            # a late tick: counts in the current bar
    assert late is None and of.cur.start == "09:21" and of.cur.vol == 270


def test_on_event_in_tick_mode_adds_no_volume_and_hands_over_the_closed_bar():
    of = OF.OrderFlow(bucket_points=5.0, log_dir="")
    of.set_tick_mode(True)
    of.on_tick(T(0), 26_000.0, 1_000, 25_999.5, 26_000.0)
    of.on_tick(T(10), 26_000.0, 1_100, 25_999.5, 26_000.0)
    assert of.on_event(T(12), 26_000.0, 999_999, 25_999.5, 26_000.0) is None
    assert of.cur.vol == 100                                               # the poll's volume was not added
    of.on_tick(T(61), 26_001.0, 1_200, 26_000.5, 26_001.0)                 # closes 09:20
    fb = of.on_event(T(62), 26_001.0, 100, 26_000.5, 26_001.0)
    assert fb is not None and fb.start == "09:20" and fb.vol == 100
    assert of.on_event(T(64), 26_001.0, 0) is None                         # handed over once
    fb2 = of.on_event(T(121), 26_001.0, 0)                                 # clock moved, no tick: closed on time
    assert fb2 is not None and fb2.start == "09:21" and fb2.vol == 100
    of.set_tick_mode(False)                                                # REST fallback: polls add volume again
    of.on_event(T(125), 26_002.0, 50, 26_001.5, 26_002.0)
    assert of.cur.vol == 50 and of.cur.source == "mixed"


def test_real_depth_order_book_imbalance():
    of = OF.OrderFlow(log_dir="")
    d = {"buy": [{"price": 1, "quantity": q} for q in (100, 200, 300, 400, 500, 999)],
         "sell": [{"price": 2, "quantity": q} for q in (100, 100, 100, 100, 100)]}
    bk = of.on_depth(1_500_000, 1_000_000, d)
    assert bk["total_ratio"] == 1.5 and bk["top5_buy"] == 1500 and bk["top5_ratio"] == 3.0


def test_footprint_csv_keeps_the_source_and_old_files_stay_readable():
    tmp = tempfile.mkdtemp()
    of = OF.OrderFlow(log_dir="")
    of.log_path = os.path.join(tmp, "fp.csv")
    of.set_tick_mode(True)
    of.on_tick(T(0), 26_000.0, 0, 25_999.5, 26_000.0)
    of.on_tick(T(1), 26_000.0, 75, 25_999.5, 26_000.0)
    of.on_tick(T(61), 26_000.0, 80, 25_999.5, 26_000.0)
    bars = OF.load_footprint_csv(of.log_path)
    assert bars["09:20"].source == "ws" and bars["09:20"].buy == 75
    old = os.path.join(tmp, "old.csv")                                     # a file written by the previous code
    with open(old, "w", newline="") as f:
        f.write(",".join(OF.FOOTPRINT_HEADER[:-1]) + "\n09:15,1,2,0.5,1.5,10,6,4,2,20.0,2,0,0:6/4,0\n")
    of2 = OF.OrderFlow(log_dir="")
    of2.log_path = old
    of2.on_event(T(0), 26_000.0, 10, 1, 2)
    of2.on_event(T(61), 26_000.0, 10, 1, 2)
    with open(old) as f:
        rows = [ln.strip().split(",") for ln in f]
    assert len(rows[0]) == 14 and len(rows[-1]) == 14                     # still 14 columns: pandas reads it
    loaded = OF.load_footprint_csv(old)
    assert loaded["09:15"].source == "rest" and loaded["09:20"].source == "rest"


# ================================================================================================ fake socket
class FakeSocket:
    def __init__(self):
        self.inbox, self.sent, self.closed = [], [], False

    def send(self, data):
        assert isinstance(data, bytes)                                     # V3: binary frames
        self.sent.append(json.loads(data))

    def recv(self, timeout):
        if self.closed:
            raise ConnectionError("closed")
        if self.inbox:
            return self.inbox.pop(0)
        time.sleep(0.005)
        raise TimeoutError

    def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def make_stream(sock=None, clock=None, **kw):
    socks = []

    def connect(url):
        s = sock or FakeSocket()
        socks.append(s)
        return s
    st = W.UpstoxStream("tok", FUT, IDX, OPT_KEYS, STEP, note=lambda m: None, authorize=lambda: "wss://fake",
                        connect=kw.pop("connect", connect), market_open=lambda: False,
                        clock=clock or time.monotonic, **kw)
    return st, socks


def test_initial_subscription_is_one_connection_with_42_option_keys():
    st, socks = make_stream()
    st.start(26_010.0)
    try:
        assert wait_for(lambda: socks and len(socks[0].sent) >= 2)
        sub = {m["data"]["mode"]: m["data"]["instrumentKeys"] for m in socks[0].sent if m["method"] == "sub"}
        assert sub["ltpc"] == [IDX]
        full = sub["full"]
        assert full[0] == FUT and len(full) == 1 + 42 and len(set(full)) == 43
        assert {OPT_KEYS[(25_500, "CE")], OPT_KEYS[(26_500, "PE")]} <= set(full)
        assert OPT_KEYS[(25_450, "CE")] not in full and len(socks) == 1
    finally:
        st.stop()


def test_recentre_after_3_strikes_subscribes_and_unsubscribes_the_right_keys():
    st, socks = make_stream()
    st.start(26_000.0)
    try:
        assert wait_for(lambda: socks and len(socks[0].sent) >= 2)
        assert st.recenter(26_090.0) == (set(), set())                     # 2 strikes away: stays
        sub, unsub = st.recenter(26_150.0)                                  # 3 strikes away: re-centre on 26150
        want_sub = {OPT_KEYS[(k, s)] for k in (26_550, 26_600, 26_650) for s in ("CE", "PE")}
        want_unsub = {OPT_KEYS[(k, s)] for k in (25_500, 25_550, 25_600) for s in ("CE", "PE")}
        assert sub == want_sub and unsub == want_unsub and st.center == 26_150 and len(st.opt_subscribed) == 42
        assert wait_for(lambda: len(socks[0].sent) >= 4)
        msgs = socks[0].sent[2:]
        assert [m["method"] for m in msgs] == ["unsub", "sub"]
        assert set(msgs[0]["data"]["instrumentKeys"]) == want_unsub
        assert set(msgs[1]["data"]["instrumentKeys"]) == want_sub and msgs[1]["data"]["mode"] == "full"
        assert len(socks) == 1                                               # same connection, no reconnect
    finally:
        st.stop()


def test_quotes_ticks_and_rate_from_messages():
    sock = FakeSocket()
    st, _ = make_stream(sock)
    st.start(26_000.0)
    try:
        sock.inbox += [message({FUT: fut_feed(26_000.0, 1_000, 25_999.5, 26_000.0, T(0)),
                                IDX: idx_feed(25_950.0, T(0))}, T(0)),
                       message({FUT: fut_feed(26_000.5, 1_075, 26_000.0, 26_000.5, T(1)),
                                OPT_KEYS[(26_000, "CE")]: opt_feed(140.0, T(1))}, T(1))]
        assert wait_for(lambda: st.updates == 4)
        ticks = st.drain_ticks()
        assert [t["vtt"] for t in ticks] == [1_000, 1_075] and ticks[1]["ts"] == T(1)
        assert st.healthy() and st.rate() > 0 and st.snapshot()[IDX]["ltp"] == 25_950.0
    finally:
        st.stop()


def test_reconnect_backoff_reauthorizes_every_time_then_401_stops():
    calls, delays = [], []
    sock = FakeSocket()

    def authorize():
        calls.append(1)
        if len(calls) == 4:
            raise W.AuthError("HTTP 401 from authorize: token expired")
        return f"wss://fake/{len(calls)}"

    def connect(url):
        if url.endswith("/1") or url.endswith("/2"):
            raise ConnectionError("refused")
        sock.closed = False
        return sock

    st = W.UpstoxStream("tok", FUT, IDX, OPT_KEYS, STEP, note=lambda m: None, authorize=authorize,
                        connect=connect, market_open=lambda: False, sleep=lambda d: delays.append(d))
    st.start(26_000.0)
    assert wait_for(lambda: st.state == "connected")
    sock.inbox.append(message({FUT: fut_feed(26_000.0, 1_000, 25_999.5, 26_000.0, T(0))}, T(0)))
    assert wait_for(lambda: st.updates == 1)                                # data arrived: the backoff resets
    sock.close()                                                            # the server drops us
    assert wait_for(lambda: st.auth_failed)
    st._thread.join(2)
    assert not st._thread.is_alive()                                        # stopped retrying
    assert delays == [1, 2, 1] and len(calls) == 4                         # fresh authorize per attempt
    assert st.state == "auth_failed" and "401" in st.error
    st.stop()


def test_backoff_sequence():
    delays = []
    st = W.UpstoxStream("tok", FUT, IDX, OPT_KEYS, STEP, note=lambda m: None, authorize=lambda: "wss://x",
                        connect=lambda url: (_ for _ in ()).throw(ConnectionError("down")),
                        market_open=lambda: False, sleep=lambda d: delays.append(d) or (len(delays) >= 7 and st._stop.set()))
    st.start(26_000.0)
    st._thread.join(3)
    assert delays == [1, 2, 5, 10, 30, 30, 30]


def test_clean_shutdown_unsubscribes_closes_and_writes_ticks():
    tmp = tempfile.mkdtemp()
    sock = FakeSocket()
    st, _ = make_stream(sock, tick_dir=tmp)
    st.start(26_000.0)
    sock.inbox.append(message({FUT: fut_feed(26_000.0, 1_000, 25_999.5, 26_000.0, T(0)),
                               OPT_KEYS[(26_000, "PE")]: opt_feed(120.0, T(0)), IDX: idx_feed(25_950.0, T(0))}, T(0)))
    assert wait_for(lambda: st.updates == 3)
    st.stop()
    assert sock.closed and sock.sent[-1]["method"] == "unsub"
    assert set(sock.sent[-1]["data"]["instrumentKeys"]) >= {FUT, IDX}
    day = feeds.today_ist().isoformat()
    files = sorted(os.listdir(os.path.join(tmp, day)))
    assert files == ["NIFTY_26000_PE.parquet", "NIFTY_FUT.parquet"]              # no index file
    df = W.read_ticks(os.path.join(tmp, day, "NIFTY_FUT.parquet"))
    assert list(df.columns) == list(W.TICK_COLUMNS)
    assert df["ltp"].iloc[0] == 26_000.0 and df["exch_time"].iloc[0] == T(0) and df["tbq"].iloc[0] == 1_200_000
    opt = W.read_ticks(os.path.join(tmp, day, "NIFTY_26000_PE.parquet"))
    assert opt["delta"].iloc[0] == 0.52 and opt["iv"].iloc[0] == 13.4


def test_tick_recorder_appends_across_flushes_and_restarts():
    tmp = tempfile.mkdtemp()
    q = {"ltp": 1.0, "vtt": 10, "ltt": T(0), "recv_ts": T(1)}
    r = W.TickRecorder(tmp)
    r.add("NIFTY_FUT", FUT, q)
    assert r.flush() == 1
    r2 = W.TickRecorder(tmp)                                                # a restart the same day
    r2.add("NIFTY_FUT", FUT, dict(q, ltp=2.0))
    r2.add("NIFTY_FUT", FUT, dict(q, ltp=3.0))
    r2.flush()
    df = W.read_ticks(os.path.join(tmp, "2026-12-10", "NIFTY_FUT.parquet"))
    assert list(df["ltp"]) == [1.0, 2.0, 3.0] and df["recv_time"].iloc[0] == T(1)


# ================================================================================================ events
class StubFeed(feeds.UpstoxFeed):
    """UpstoxFeed without the network: a REST chain built from fixed rows, a REST futures quote."""

    def __init__(self, spot=26_000.0):
        self.cfg, self.n, self.poll = StrategyConfig(), 12, 0.01
        self.expiry, self.fut_key, self.prev_vol, self.opt_keys = "2026-12-15", FUT, None, {}
        self.spot, self.rest_vol, self.rest_calls = spot, 0, 0

    def chain_rows(self):
        rows = []
        for k in STRIKES:
            side = lambda s, px: {"instrument_key": OPT_KEYS[(k, s)],
                                  "market_data": {"ltp": px, "oi": 1e6, "prev_oi": 9e5, "volume": 1000,
                                                  "bid_price": px - 1, "ask_price": px + 1, "bid_qty": 10,
                                                  "ask_qty": 20, "close_price": px + 3},
                                  "option_greeks": {"iv": 14.0, "delta": 0.4, "gamma": 0.001, "theta": -9.0,
                                                    "vega": 8.0}}
            rows.append({"strike_price": k, "underlying_spot_price": self.spot, "pcr": 1.1,
                         "call_options": side("CE", max(1.0, self.spot - k + 100)),
                         "put_options": side("PE", max(1.0, k - self.spot + 100))})
        return rows

    def fetch(self):
        self.rest_calls += 1
        self.rest_vol += 500
        chain, wide = self.chains_from_rows(self.chain_rows(), self.spot)
        dv = 0 if self.prev_vol is None else max(0, self.rest_vol - self.prev_vol)
        self.prev_vol = self.rest_vol
        return {"ts": feeds.now_ist(), "spot": self.spot, "fut": self.spot + 50, "fut_vol": dv,
                "fut_bid": self.spot + 49.9, "fut_ask": self.spot + 50.1, "fut_vwap_exchange": None,
                "fut_close": None, "fut_buy_qty": 1e6, "fut_sell_qty": 1e6, "fut_oi": None, "fut_depth": None,
                "pcr_upstox": 1.1, "chain": chain, "chain_wide": wide}


def test_ws_event_has_the_rest_event_keys_and_streamed_values():
    sock = FakeSocket()
    st, _ = make_stream(sock)
    st.start(26_000.0)
    feed = StubFeed()
    try:
        ev_rest = feed.fetch()
        sock.inbox.append(message({FUT: fut_feed(26_050.0, 5_000, 26_049.5, 26_050.0, T(0)),
                                   IDX: idx_feed(26_000.0, T(0)),
                                   OPT_KEYS[(26_000, "CE")]: opt_feed(140.0, T(0), oi=3e6)}, T(0)))
        assert wait_for(lambda: st.updates == 3)
        wsev = W.WsEvents(st, feed, note=lambda m: None)
        wsev.refresh_rest(force=True)
        feed.prev_vol = None
        ev = wsev.event()
        assert set(ev_rest) <= set(ev)
        assert ev["spot"] == 26_000.0 and ev["fut"] == 26_050.0 and ev["fut_vol"] == 0
        assert (ev["fut_bid"], ev["fut_ask"], ev["fut_buy_qty"], ev["fut_sell_qty"]) == (26_049.5, 26_050.0,
                                                                                          1_200_000, 900_000)
        assert len(ev["fut_depth"]["buy"]) == 5 and ev["feed"] == "ws"
        leg = ev["chain"].strikes[26_000]["CE"]
        assert (leg.ltp, leg.oi, leg.oi_prev, leg.bid, leg.ask, leg.delta, round(leg.iv, 3)) == (
            140.0, 3e6, 9e5, 139.5, 140.5, 0.52, 0.134)                     # streamed + REST prev-day OI
        assert ev["chain"].strikes[26_100]["CE"].ltp == 1.0                 # no stream quote yet: the REST value
        assert len(ev["chain"].strikes) == 25 and len(ev["chain_wide"].strikes) == 31
        sock.inbox.append(message({FUT: fut_feed(26_051.0, 5_300, 26_050.5, 26_051.0, T(2))}, T(2)))
        assert wait_for(lambda: st.updates == 4)
        assert wsev.event()["fut_vol"] == 300
    finally:
        st.stop()


# ================================================================================================ fallback
class StubRec:
    def __init__(self):
        self.sources = []

    def after_event(self, strat, profile, ev, source="live"):
        self.sources.append(source)


def test_stale_feed_falls_back_to_rest_and_recovers(monkeypatch):
    monkeypatch.setattr(C, "market_open_now", lambda: True)
    clock = Clock()
    sock = FakeSocket()
    st, _ = make_stream(sock, clock=clock)
    feed = StubFeed()
    col = C.Collector()
    col.data_dir = tempfile.mkdtemp()
    col.source, col.status = "upstox", "live"
    cfg = Config()
    strat = LiveStrategy(cfg.strategy, Alerter(cfg.alerts, 65, quiet=True))
    col.alerter = strat.alert
    rec = StubRec()
    wsev = W.WsEvents(st, feed, note=lambda m: None, clock=clock)
    wsev.refresh_rest(force=True)
    st.start(26_000.0)
    stop = threading.Event()
    gen = col._gen
    vol = [10_000]

    def push(sec):
        vol[0] += 75
        sock.inbox.append(message({FUT: fut_feed(26_050.0, vol[0], 26_049.5, 26_050.0, T(sec)),
                                   IDX: idx_feed(26_000.0, T(sec))}, T(sec)))

    th = threading.Thread(target=col._live_loop, args=(gen, stop, False, feed, strat, None, None, rec, st, wsev,
                                                       None, DAY, None), daemon=True)
    try:
        push(0)
        push(1)
        th.start()
        # 1) streaming
        assert wait_for(lambda: "ws" in rec.sources and col.feed_info and col.feed_info["type"] == "WebSocket")
        assert not col.feed_info["stale"] and strat.flow.tick_mode
        # 2) no futures update for > 10 s: stale -> REST fallback (the stream keeps running)
        clock.t += W.STALE_S + 1
        n = len(rec.sources)
        assert wait_for(lambda: rec.sources[n:].count("live") >= 3)
        assert col.feed_info["type"] == "REST fallback" and col.feed_info["stale"] is True
        assert not strat.flow.tick_mode and feed.rest_calls >= 3
        assert any("Feed stale" in m for _, m in col.log)
        # 3) the stream delivers again: back to the WebSocket
        push(20)
        n = len(rec.sources)
        assert wait_for(lambda: rec.sources[n:].count("ws") >= 2)
        assert col.feed_info["type"] == "WebSocket" and not col.feed_info["stale"] and strat.flow.tick_mode
        assert any("back from REST fallback" in m for _, m in col.log)
        assert len(st.drain_ticks()) == 0                                   # every tick went to the order flow
    finally:
        stop.set()
        th.join(5)
        st.stop()
    assert strat.flow.cur is not None and strat.flow.cur.source in ("ws", "mixed")


def test_auth_failure_stops_the_desk_with_a_login_message(monkeypatch):
    monkeypatch.setattr(C, "market_open_now", lambda: True)
    st = W.UpstoxStream("tok", FUT, IDX, OPT_KEYS, STEP, note=lambda m: None,
                        authorize=lambda: (_ for _ in ()).throw(W.AuthError("HTTP 401")), market_open=lambda: False)
    st.start(26_000.0)
    assert wait_for(lambda: st.auth_failed)
    col = C.Collector()
    col.data_dir = tempfile.mkdtemp()
    cfg = Config()
    strat = LiveStrategy(cfg.strategy, Alerter(cfg.alerts, 65, quiet=True))
    with pytest.raises(RuntimeError, match="Log in to Upstox again"):
        col._live_loop(col._gen, threading.Event(), False, StubFeed(), strat, None, None, StubRec(), st,
                       W.WsEvents(st, StubFeed()), None, DAY, None)
    st.stop()


# ================================================================================================ engines unchanged
def test_full_simulator_day_still_produces_identical_trades():
    import test_engine_a as E
    key = "7|2026-12-04|live"
    with open(E.GOLDEN, encoding="utf-8") as f:
        expected = json.load(f)[key]
    got, s, _, _, _ = E.run(7, date(2026, 12, 4), "live", tempfile.mkdtemp())
    assert got == expected
    assert s.flow.bars and all(b.source == "rest" for b in s.flow.bars)     # the Simulator is not tick data
