"""Background data collector used by the dashboard (one process does everything).

It runs in a thread inside the Streamlit app:  poll Upstox (or the simulator) -> rules engine + order flow
-> optional Claude review -> alerts -> a fresh `state` dict that the page displays.
Only one collector exists per app, however many browser tabs are open.

Every start or restart RESUMES THE WHOLE DAY FROM 09:15 (resume.py): restore what this desk saved earlier today
(session_store.py), backfill the minutes it missed from Upstox, replay them through every engine (no alerts,
toasts or Claude), then go live. While running, each closed minute is saved so the next restart can restore it.
After hours / weekends: the most recent session is rebuilt and shown as closed. Offline: saved data only.

Live Upstox data comes from the Market Data Feed V3 WebSocket by default (ws_feed.py): every ~2 s cycle reads the
latest streamed state instead of calling REST, and every futures update feeds the order flow (OrderFlow.on_tick).
If the stream goes stale (no futures update for 10 s) the loop falls back to REST polling and switches back once the
stream delivers again. "REST polling" in the sidebar skips the WebSocket entirely.
"""
import os
import tempfile
import threading
import time
import traceback
from datetime import datetime, time as dtime, timedelta

import feeds
import paths as P
import market_profile as MP
import resume as R
import session_store as SS
import state as STATE
import strategy as S
from alerts import Alerter
from config import Config
from trigger_bridge import TriggerBridge
from triggers import TriggerConfig

TOKEN_FILE = ".upstox_token"


def market_open_now():
    n = feeds.now_ist()
    if n.weekday() >= 5:
        return False
    return (9, 15) <= (n.hour, n.minute) < (15, 30)


# ----------------------------------------------------------------------------- Upstox login (in the page)
def upstox_login_url(cfg):
    import urllib.parse
    u = cfg.upstox
    return ("https://api.upstox.com/v2/login/authorization/dialog?" +
            urllib.parse.urlencode({"response_type": "code", "client_id": u.api_key, "redirect_uri": u.redirect_uri}))


def upstox_exchange(cfg, pasted):
    """Turn the pasted redirect address (or bare code) into the day's access token and save it."""
    import urllib.parse
    u = cfg.upstox
    code = urllib.parse.parse_qs(urllib.parse.urlparse(pasted.strip()).query).get("code", [pasted.strip()])[0]
    data = urllib.parse.urlencode({"code": code, "client_id": u.api_key, "client_secret": u.api_secret,
                                   "redirect_uri": u.redirect_uri, "grant_type": "authorization_code"}).encode()
    resp = feeds.http_json("https://api.upstox.com/v2/login/authorization/token", data=data,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    with open(TOKEN_FILE, "w") as f:
        f.write(resp["access_token"])
    return True


def saved_token(cfg):
    if cfg.upstox.access_token:
        return cfg.upstox.access_token
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE).read().strip()
    return ""


def token_age_note():
    if not os.path.exists(TOKEN_FILE):
        return "no token saved"
    t = datetime.fromtimestamp(os.path.getmtime(TOKEN_FILE))
    return f"token saved {t:%d %b %H:%M} (Upstox tokens expire every morning ~03:30 IST)"


# ----------------------------------------------------------------------------- collector
def default_sim_seed(day):
    """Same synthetic day all day long (so a restart resumes it), a new one each date."""
    return int(day.strftime("%Y%m%d")) % 1000


class _Recorder:
    """Saves each closed minute of the running session (futures, spot, chain) through the SessionStore queue."""

    def __init__(self, store, strat, profile):
        self.store, self.day = store, store.day
        self.n_fut = len(strat.fut.candles)
        self.last_spot = max(profile.candles) if (profile is not None and profile.candles) else None
        self.chain_min = self.chain = self.fut_px = self.oi = None

    def after_event(self, strat, profile, ev, source="live"):
        try:
            cs = strat.fut.candles
            while self.n_fut < len(cs):
                c = cs[self.n_fut]
                t = datetime.combine(self.day, datetime.strptime(c.start, "%H:%M").time())
                self.store.write_fut(t, c.o, c.h, c.l, c.c, c.v, getattr(c, "pv", c.c * c.v), self.oi, source)
                self.n_fut += 1
            self.oi = ev.get("fut_oi") if ev.get("fut_oi") is not None else self.oi
            if profile is not None and profile.candles:
                newest = max(profile.candles)
                if self.last_spot is None or newest > self.last_spot:
                    for t in sorted(k for k in profile.candles if self.last_spot is None or k > self.last_spot):
                        c = profile.candles[t]
                        self.store.write_spot(t, c.o, c.h, c.l, c.c, source)
                    self.last_spot = newest
            m = ev["ts"].replace(second=0, microsecond=0)
            if self.chain_min is not None and m != self.chain_min and self.chain is not None:
                self.store.write_chain(self.chain_min, self.chain, self.fut_px)
            self.chain_min, self.chain, self.fut_px = m, ev.get("chain"), ev.get("fut")
        except Exception:                         # saving must never stop the desk
            pass


class Collector:
    def __init__(self):
        self.cfg = Config()
        self.data_dir = P.DATA_DIR             # absolute (paths.py): same files whatever the working directory
        self.state = None
        self.instrument = None                 # the futures contract the order flow is built from (debug line)
        self.status = "stopped"
        self.status_detail = ""            # e.g. "resumed from 09:15" / "Last session: 2026-12-02 (closed)"
        self.notice = None                 # a clear message for the header (offline, login missing...)
        self.resume_note = ""              # "Resuming today: restored ..., backfilled ..., replaying... done"
        self.resume_info = None
        self.source = None
        self.error = None
        self.log = []                      # (time, message) for the page
        self.polls = 0
        self._thread = None
        self._stop = threading.Event()
        self._gen = 0
        self.strat = None
        self.alerter = None
        self.trigger_cfg = TriggerConfig()     # shared with the sidebar settings; the engine reads it live
        self.bridge = None
        self.store = None
        self._trig_err = None
        self.profile_cfg = MP.ProfileSettings()  # Market Profile settings, shared with the sidebar
        self.profile = None
        self._prof_err = None
        self.engine_lock = threading.RLock()   # the trigger engine: the event loop and the command loop never overlap
        self.created = time.time()             # app.py: a ⟳ Restart after a code update builds a new Collector
        self.feed_mode = "ws"                  # Upstox data: "ws" (WebSocket, REST as fallback) or "rest" (polling)
        self.feed_info = None                  # for the status strip: type, stale, updates/s, last update age
        self._stream = None                    # ws_feed.UpstoxStream while it runs

    CODE_VERSION = 5                           # bump with changes the running desk must pick up (app.py checks it)

    # ---- control
    # Every Start begins a new "run" with its own stop flag. Stop (or a restart with another source) takes effect
    # at once on the page: an old thread may still be finishing an Upstox request or a Claude call, but it can no
    # longer publish or change the status, and it exits on its own.
    def running(self):
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self, source="upstox", claude=False, speed=30.0, seed=None, start_at=None, feed_mode=None):
        if self.running():
            self.stop()
        self._stop_stream(self._stream)        # never two WebSocket connections (Upstox allows 2 per user)
        if feed_mode in ("ws", "rest"):
            self.feed_mode = feed_mode
        self.feed_info = None
        self._gen += 1
        self._stop = threading.Event()
        self.error, self.polls, self.state, self.log = None, 0, None, []
        self.notice, self.resume_note, self.resume_info, self.status_detail = None, "", None, ""
        self.source, self.instrument = source, None
        self.status = "starting"
        target = self._run_upstox if source == "upstox" else self._run_sim
        gen = self._gen

        def run(**kw):
            try:
                target(**kw)
            finally:
                if self._mine(gen):
                    P.remove_lock(self.data_dir)
        P.write_lock(self.data_dir)          # data/desk.lock: reset_history.py refuses while it exists
        self._thread = threading.Thread(target=run, daemon=True,
                                        kwargs={"claude": claude, "speed": speed, "seed": seed, "start_at": start_at,
                                                "gen": gen, "stop": self._stop})
        self._thread.start()
        threading.Thread(target=self._command_loop, args=(gen, self._stop), daemon=True,  # every start path
                         name="desk-commands").start()

    # ---- page -> desk commands (desk_commands.py): manual exits; heartbeat for "Desk: connected"
    def _beat_info(self):
        import trade_block
        b = self.bridge
        e = b.engine if b is not None else None
        now = feeds.now_ist().replace(tzinfo=None)
        gate = getattr(e, "entry_gate", None) if e is not None else None
        return {"status": self.status, "source": self.source, "session": getattr(e, "session_key", None),
                "replay": bool(getattr(b, "replay", False)), "code": self.CODE_VERSION,
                "data_dir": os.path.abspath(self.data_dir),
                "open": [g.id for g in (e.open_trades if e is not None else [])],
                "block_check": gate is not None, "blocked_now": bool(gate(now)) if gate else False,
                "day": str(getattr(e, "day", "") or "")}

    def _command_loop(self, gen, stop):
        import desk_commands as DC
        errs = None
        while not stop.is_set() and self._mine(gen):
            try:
                DC.beat(self._beat_info(), self.data_dir)
                self._handle_commands(DC)
                errs = None
            except Exception as e:                       # logged once per distinct error; the loop carries on
                if str(e) != errs:
                    errs = str(e)
                    self.note(f"Desk command loop error: {e}")
                    self.note(traceback.format_exc(limit=4))
            stop.wait(0.5)
        try:
            DC.beat_end(self.data_dir)
        except Exception:
            pass

    MAX_CMD_AGE_S = 120                        # an exit not applied within 2 min is dropped (never applied late)

    def _handle_commands(self, DC):
        """Page commands for the LIVE desk: "exit" (a trade of this engine, never during a catch-up replay; at the
        live bid at execution) and "block" / "unblock" (answers whether the engines check trade_block.json)."""
        import paper_exit as PX
        b = self.bridge
        now = feeds.now_ist().replace(tzinfo=None)
        me = f"desk pid {os.getpid()}"
        for c in DC.pending("block", self.data_dir) + DC.pending("unblock", self.data_dir):
            if DC.claim(c["id"], me, self.data_dir):
                info = self._beat_info()
                ok = info["block_check"]
                DC.finish(c["id"], "done" if ok else "failed",
                          {"block_check": ok, "blocked_now": info["blocked_now"],
                           "msg": None if ok else "this desk's engines have no block check (not the live desk)"},
                          self.data_dir)
                self.note(f"{c['kind'].title()} new trades: engines {'see it' if ok else 'have no block check'}"
                          f" (blocked now: {info['blocked_now']})")
        if b is None or b.replay or b.last_snap is None or b.engine.session_key != "LIVE":
            return
        e = b.engine
        known = {g.id for g in e.signals}
        changed = False
        for c in DC.pending("exit", self.data_dir):
            if c["trade_id"] not in known:               # another desk's trade
                continue
            if not DC.claim(c["id"], me, self.data_dir):
                continue
            try:
                age = (now - datetime.fromisoformat(c["created"])).total_seconds()
            except (TypeError, ValueError):
                age = 0
            if age > self.MAX_CMD_AGE_S:
                res = {"ok": False, "status": "expired", "id": c["trade_id"],
                       "msg": f"sent {age:.0f}s ago: not applied late, the trade stays open"}
            else:
                try:
                    with self.engine_lock:
                        res = PX.handle_exit(e, b.last_snap, c, now=now)
                        changed = changed or bool(res and res.get("ok"))
                except Exception as ex:
                    res = {"ok": False, "status": "error", "msg": f"exit failed: {ex}", "id": c["trade_id"]}
                    self.note(f"Manual exit error: {ex}")
                    self.note(traceback.format_exc(limit=4))
            res = res or {"ok": False, "status": "error", "msg": "trade not found", "id": c["trade_id"]}
            DC.finish(c["id"], "done" if res.get("ok") else "skipped" if res.get("status") == "already closed"
                      else "failed", res, self.data_dir)
            self.note(f"Manual exit {c['trade_id']}: {res.get('status')}"
                      + (f" @ {res.get('exit_price')} net {res.get('net')}" if res.get("ok") else ""))
        if changed:
            self._republish()

    def _republish(self):
        """Publish the trigger state again right away (the closed trade leaves the open-trade cards)."""
        b = self.bridge
        if self.state is None or b is None or b.last_snap is None:
            return
        with self.engine_lock:
            st = dict(self.state)
            st["triggers"] = b.pack(b.last_snap)
        self.state = st
        try:
            STATE.publish(st, os.path.join(self.data_dir, "live_state.json"))
        except OSError:
            pass

    def stop(self):
        self._stop.set()
        self._gen += 1                      # anything the old thread still produces is ignored
        self.status = "stopped"
        self._stop_stream(self._stream)
        P.remove_lock(self.data_dir)

    def _stop_stream(self, s):
        """Unsubscribe, close this WebSocket and write its buffered tick files (None: nothing to do)."""
        if s is None:
            return
        if s is self._stream:
            self._stream = None
        try:
            s.stop()
        except Exception as e:
            self.note(f"WebSocket stop: {e}")

    # ---- days before the history start date (reset_history.py): shown, never saved
    PRE_START_BANNER = "Before your history start date: not saved"

    def _pre_start(self, day):
        return P.before_start(day, self.data_dir)

    def _day_files(self, day, sub="session", footprint=True):
        """(session root, footprint path, journal path) for a day. A day before the history start date is
        DISPLAY-ONLY: minutes go to a throwaway temp folder, no footprint CSV, no journal / results / archive."""
        if self._pre_start(day):
            tmp = tempfile.mkdtemp(prefix="desk_preview_")
            self.notice = f"{self.PRE_START_BANNER} ({day} is before {P.start_date(self.data_dir)})."
            self.note(f"{day}: {self.PRE_START_BANNER.lower()} (display only)")
            return tmp, (os.path.join(tmp, "footprint.csv") if footprint else None), None
        return (os.path.join(self.data_dir, sub),
                os.path.join(self.data_dir, f"footprint_{day:%Y-%m-%d}.csv") if footprint else None,
                os.path.join(self.data_dir, "trade_triggers.jsonl"))

    def _mine(self, gen):
        return gen == self._gen

    def _set_status(self, gen, status, detail=None):
        if self._mine(gen):
            self.status = status
            if detail is not None:
                self.status_detail = detail

    def status_label(self):
        st = (self.status or "stopped").upper()
        return f"{st} ({self.status_detail})" if self.status_detail else st

    def note(self, msg):
        self.log.append((datetime.now().strftime("%H:%M:%S"), msg))
        self.log = self.log[-200:]

    # ---- shared pieces
    def _new_strategy(self, claude, live):
        analyst = None
        if claude:
            from claude_analyst import ClaudeAnalyst
            analyst = ClaudeAnalyst(self.cfg.analyst.backend, self.cfg.analyst.model or None)
        self.alerter = Alerter(self.cfg.alerts, self.cfg.strategy.lot_size, quiet=True)
        strat = S.LiveStrategy(self.cfg.strategy, self.alerter, analyst=analyst,
                               review_every_min=self.cfg.analyst.review_every_min, flow_log=live)
        if live is True:                         # the live desk (not the Simulator): "Block further trades today"
            import trade_block
            strat.entry_gate = trade_block.gate(self.data_dir)
        return strat

    def _new_bridge(self, journal, session_key="LIVE"):
        if journal is None:                      # display only (a day before the history start date)
            return TriggerBridge(self.trigger_cfg, journal_path=None, results_path=None,
                                 strike_step=self.cfg.strategy.strike_step, note=self.note, session_key=session_key,
                                 alert_cfg=None)

        # History: archive any finished day that has no archive yet (or whose journal changed), in the background
        def archive():
            import history_store as HS
            built = HS.ensure_archives(os.path.dirname(journal) or ".", HS.source_of(journal))
            if built:
                self.note(f"History: archived {', '.join(built)}")
        threading.Thread(target=archive, daemon=True).start()
        bridge = TriggerBridge(self.trigger_cfg, journal_path=journal, strike_step=self.cfg.strategy.strike_step,
                               note=self.note, session_key=session_key, alert_cfg=self.cfg.alerts)
        if session_key == "LIVE":                # the live desk only: "Block further trades today"
            import trade_block
            bridge.engine.entry_gate = trade_block.gate(self.data_dir)
        return bridge

    def _attach_journal(self, strat, day, sim=False, session="LIVE", display_only=False):
        """Engine A journal (strategy_journal.py): every ENTRY / SL_MOVED / EXIT / SKIPPED / CLAUDE_VIEW of this run,
        LIVE or REPLAY. Display-only days (before the history start date) write nothing. Also archives, in the
        background, any finished day of Engine A's history that has no archive yet (strategy_history.py)."""
        import strategy_journal as SJ
        src = "SIM" if sim else "LIVE"
        path = None if display_only else SJ.journal_path(self.data_dir, src)
        j = SJ.StrategyJournal(path, session, day, data_dir=self.data_dir, note=self.note)
        strat.on_trade, strat.journal = j.record, j
        if path is not None:
            def archive():
                import strategy_history as SH
                built = SH.ensure_archives(self.data_dir, src)
                if built:
                    self.note(f"Engine A history: archived {', '.join(built)}")
            threading.Thread(target=archive, daemon=True).start()
        return j

    def _new_profile(self, strat=None):
        mp = MP.MarketProfile(self.profile_cfg, note=self.note)
        if strat is not None:
            strat.profile = mp                   # the Claude analyst adds mp.summary() to its market summary
        return mp

    def _profile_err(self, e):
        if str(e) != self._prof_err:
            self._prof_err = str(e)
            self.note(f"Market profile error: {e}")
            self.note(traceback.format_exc(limit=3))

    def _tick_profile(self, profile, ev):
        try:
            if profile is not None:
                profile.on_tick(ev["ts"], ev["spot"])
        except Exception as e:                   # the profile must never stop the desk
            self._profile_err(e)

    def _publish(self, strat, ev, source, gen, bridge=None, profile=None, update_bridge=True):
        if not self._mine(gen):
            return
        j = getattr(strat, "journal", None)
        if j is not None:                        # Engine A: archive the day once the square-off has passed
            try:
                j.after_square_off(ev["ts"], self.cfg.strategy.square_off_at)
            except Exception:
                pass
        st = STATE.build(strat, ev, self.cfg.strategy, source, self.alerter)
        p_levels = p_day = None
        if profile is not None:
            try:
                p_levels, p_day = profile.profile_levels(), profile.day_type_label
            except Exception as e:
                self._profile_err(e)
        if bridge is not None:
            try:
                with self.engine_lock:
                    st["triggers"] = (bridge.update(strat, ev, profile_levels=p_levels, day_type=p_day)
                                      if update_bridge else bridge.pack(bridge.last_snap))
                self._trig_err = None
            except Exception as e:             # the trigger engine must never stop the desk
                if str(e) != self._trig_err:
                    self._trig_err = str(e)
                    self.note(f"Trade triggers error: {e}")
                    self.note(traceback.format_exc(limit=3))
        if profile is not None:
            try:
                b = bridge.engine.basis.value if bridge is not None else None
                if b is None and ev.get("fut") and ev.get("spot"):
                    b = ev["fut"] - ev["spot"]
                st["profile"] = profile.to_state(b, ev["spot"], ev["fut"])
            except Exception as e:
                self._profile_err(e)
        st["resume"] = self.resume_info
        st["status_label"] = self.status_label()
        if isinstance(st.get("profile"), dict):
            st["profile"]["resume"] = self.resume_info
        if not self._mine(gen):
            return
        # who is publishing: lets a chart server in ANOTHER app process (port 8502) serve this desk (livechart.py)
        st["desk"] = {"pid": os.getpid(), "status": self.status, "source": self.source, "polls": self.polls,
                      "instrument": self.instrument, "feed": self.feed_info}
        self.state = st
        try:
            STATE.publish(st, os.path.join(self.data_dir, "live_state.json"))   # also for other tools / analysis
        except OSError:
            pass

    # ---- resume: restore -> backfill -> catch up
    def _resume(self, gen, stop, strat, profile, bridge, store, until, backfill_fn, label, is_today=True,
                basis_updates=1):
        """Returns (ResumeReport, last replayed event or None). Never raises for missing data."""
        day = store.day
        rep = R.ResumeReport(day=day, until=until, source_label=label, is_today=is_today)
        self._set_status(gen, "resuming")
        saved = store.load_minutes(until)
        fps = store.load_footprint()
        for t, m in saved.items():
            if t in fps:
                m.flow, m.flow_saved = fps[t], True
        rep.restored = SS.runs(saved)
        need = [t for t in SS.session_minutes(day, until) if t not in saved]
        back = {}
        if need:
            self.resume_note = rep.text() + f" (fetching {len(need)} minutes from {label}...)"
            try:
                back, probs = backfill_fn(need)
            except Exception as e:
                back, probs = {}, [f"backfill failed: {e}"]
            rep.problems += probs
            for p in probs:
                self.note(f"Backfill problem: {p}")
            for t, m in back.items():
                if t in fps:
                    m.flow, m.flow_saved = fps[t], True
        rep.backfilled = SS.runs(back)
        rep.missing = SS.find_gaps(set(saved) | set(back), day, until)
        minutes = SS.merge_minutes(saved, back)
        rep.estimated_flow = SS.runs(m.t for m in minutes if m.flow is None or m.flow.estimated)
        records = SS.read_journal(bridge.engine.journal_path, day, bridge.engine.session_key) if bridge else []
        cov = (max(saved) + timedelta(minutes=1)) if saved else None
        if bridge is not None:
            rep.signals_restored = bridge.engine.restore(records, until, cov)
        self.resume_note = rep.text()
        self.note(rep.text())
        n0 = len(bridge.engine.signals) if bridge else 0
        t0 = time.time()

        def progress(i, n, m):
            if i == n or i % 30 == 0:
                self.resume_note = rep.text() + f" {m.hhmm} ({i}/{n})"

        last_ev = R.catch_up(minutes, strat, profile, bridge, store, basis_updates_per_min=basis_updates,
                             progress=progress, stop=stop, bucket=self.cfg.strategy.flow_bucket_points)
        if bridge is not None:
            rep.signals_replayed = len(bridge.engine.signals) - n0
        rep.done = True
        self.resume_note = rep.text()
        self.note(rep.text() + f" [{len(minutes)} minutes in {time.time() - t0:.1f} s]")
        store.flush(2.0)
        return rep, last_ev

    def _detail(self, rep, live):
        first = SS.session_minutes(rep.day, rep.until)[:1]
        if not rep.missing:
            return "resumed from 09:15" if live else f"Last session: {rep.day} (closed)"
        if first and rep.missing[0][0] == first[0]:
            have_from = rep.missing[0][1] + timedelta(minutes=1)
            return f"data from {have_from:%H:%M} only: backfill failed, see log"
        return f"resumed from 09:15, gaps {SS.fmt_runs(rep.missing)}: see log"

    def _session_day(self, token, now):
        """(day to show, is it live now). A weekday with no candles by 09:20 counts as a holiday."""
        today = now.date()
        open_now = now.weekday() < 5 and dtime(9, 15) <= now.time() < dtime(15, 30)
        cands, d = [], today
        if today.weekday() < 5 and now.time() >= dtime(9, 15):
            cands.append(today)
        d = today - timedelta(days=1)
        while len(cands) < 7:
            if d.weekday() < 5:
                cands.append(d)
            d -= timedelta(days=1)
        if open_now and now.time() < dtime(9, 20):
            return today, True
        for d in cands:
            try:
                rows, _ = MP.fetch_candle_rows(token, MP.INDEX_KEY, d, today)
            except Exception as e:
                self.note(f"Could not check the session of {d} ({e}); assuming it")
                return d, open_now and d == today
            if rows:
                return d, open_now and d == today
            self.note(f"No NIFTY 50 candles for {d} (holiday?)")
        return cands[0], False

    # ---- Upstox
    def _run_upstox(self, claude=False, gen=0, stop=None, **_):
        stream = None
        try:
            token = saved_token(self.cfg)
            if not token:
                return self._run_offline(gen, stop, claude, "No Upstox login for today (use 'Log in to Upstox')")
            self._set_status(gen, "connecting")
            self.note("Connecting to Upstox (downloading the instrument list, ~10 s)...")
            try:
                feed = feeds.UpstoxFeed(self.cfg.strategy, token)
            except Exception as e:
                return self._run_offline(gen, stop, claude, f"Upstox not reachable ({e})")
            self.note(f"Connected. Option expiry {feed.expiry}, futures {getattr(feed, 'fut_symbol', '')} "
                      f"({feed.fut_key}, expiry {getattr(feed, 'fut_expiry', None):%d %b %Y})"
                      if getattr(feed, "fut_expiry", None) else
                      f"Connected. Option expiry {feed.expiry}, futures {feed.fut_key} (expiry unknown)")
            for msg in getattr(feed, "fut_notes", []):
                self.note(msg)
            self.instrument = f"{getattr(feed, 'fut_symbol', '') or 'Nifty futures'} ({feed.fut_key})"
            now = feeds.now_ist()
            day, live = self._session_day(token, now)
            strat = self._new_strategy(claude, live=True)
            sroot, fpath, journal = self._day_files(day)
            self._attach_journal(strat, day, False, "LIVE", display_only=journal is None)
            store = SS.SessionStore(sroot, day, footprint_path=fpath, note=self.note)
            if strat.flow:
                strat.flow.log_path = store.footprint_path
            bridge = self._new_bridge(journal, "LIVE")
            bridge.load_upstox(feed, token, day=day)
            profile = self._new_profile(strat)
            self.note("Market profile: loading NIFTY 50 spot candles (previous days cached in data/profile_history)")
            profile.load_upstox(token, day, backfill_today=False)     # today's minutes come from the resume
            stream = wsev = None
            if live and self.feed_mode == "ws":
                stream, wsev = self._start_stream(feed, token, gen)
            prev_oi = {}
            if live:
                try:
                    first = feed.fetch()
                    if first:
                        prev_oi = {(k, sd): l.oi_prev for k, legs in first["chain"].strikes.items()
                                   for sd, l in legs.items() if l.oi_prev is not None}
                except Exception as e:
                    self.note(f"First poll failed ({e}); option prev-day OI unknown for backfilled minutes")
            until = now.replace(second=0, microsecond=0) if live else datetime.combine(day, dtime(15, 30))

            def backfill(need):
                return R.upstox_backfill(token, feed, day, need, store.opt_dir, self.cfg.strategy, self.note,
                                         prev_oi, today=now.date())

            basis_updates = max(1, int(60 / max(feed.poll, 0.5)))       # same basis smoothing as live polling
            rep, last_ev = self._resume(gen, stop, strat, profile, bridge, store, until, backfill, "Upstox",
                                        is_today=(day == now.date()), basis_updates=basis_updates)
            if live:                         # minutes that passed while replaying: fetch and replay them too
                until2 = feeds.now_ist().replace(second=0, microsecond=0)
                if until2 > until and not stop.is_set():
                    need = [t for t in SS.session_minutes(day, until2) if t >= until]
                    try:
                        back, probs = backfill(need)
                        if back:
                            ev2 = R.catch_up(SS.merge_minutes({}, back), strat, profile, bridge, store,
                                             basis_updates_per_min=basis_updates,
                                             bucket=self.cfg.strategy.flow_bucket_points)
                            last_ev = ev2 or last_ev
                        rep.backfilled = SS.runs(SS.expand(rep.backfilled) + list(back))
                        rep.missing = SS.find_gaps(SS.expand(rep.restored) + SS.expand(rep.backfilled), day, until2)
                        rep.until = until = until2
                        self.note(f"Re-check: {len(back)} more minutes replayed up to {until2:%H:%M}")
                    except Exception as e:
                        self.note(f"Re-check after the replay failed: {e}")
            self.resume_info = rep.info(f"{until:%H:%M}" if live else None)
            if self._mine(gen):
                self.strat, self.bridge, self.profile, self.store = strat, bridge, profile, store
            if last_ev is not None:
                self._publish(strat, last_ev, "UPSTOX (resumed)", gen, bridge, profile, update_bridge=False)
            if not live:
                return self._closed_loop(gen, stop, claude, strat, bridge, profile, last_ev, day, "UPSTOX", rep)
            self._set_status(gen, "live", self._detail(rep, True))
            rec = _Recorder(store, strat, profile)
            if stream is not None:
                stream.drain_ticks()             # ticks of minutes the catch-up already replayed
            try:
                return self._live_loop(gen, stop, claude, feed, strat, bridge, profile, rec, stream, wsev,
                                       last_ev, day, rep)
            finally:
                self._stop_stream(stream)
        except Exception as e:
            self._stop_stream(stream)
            if self._mine(gen):
                self.error = str(e)
                self.status = "error"
                self.note("ERROR: " + str(e))
                self.note(traceback.format_exc(limit=3))

    # ---- the WebSocket (ws_feed.py)
    def _start_stream(self, feed, token, gen):
        """Start the V3 WebSocket (before the resume, so it is warm when the live loop begins). (stream, events) or
        (None, None) if it cannot start: the desk then polls REST."""
        import ws_feed as W
        try:
            keys = feed.option_keys()
            spot = None
            try:
                rows = feed.chain_rows()
                spot = rows[0]["underlying_spot_price"] if rows else None
            except Exception:
                rows = None
            stream = W.UpstoxStream(token, feed.fut_key, feed.INDEX_KEY, keys, self.cfg.strategy.strike_step,
                                    tick_dir=os.path.join(self.data_dir, "ticks"), note=self.note,
                                    market_open=market_open_now, fixtures_dir=P.root("tests", "fixtures", "upstox_v3"))
            if not stream.window(int(round((spot or 0) / self.cfg.strategy.strike_step) * self.cfg.strategy.strike_step)):
                self.note("WebSocket: no option keys for the ATM window; streaming futures and spot only")
            if not self._mine(gen):
                return None, None
            self._stop_stream(self._stream)
            self._stream = stream.start(spot)
            wsev = W.WsEvents(stream, feed, note=self.note)
            wsev.rows, wsev.rows_at = rows, (time.monotonic() if rows else None)
            self.note(f"WebSocket (Upstox V3): connecting; {len(stream.opt_subscribed)} option keys around ATM "
                      f"{stream.center}, ticks recorded to data/ticks/")
            return stream, wsev
        except Exception as e:
            self.note(f"WebSocket not started ({e}); using REST polling")
            self.note(traceback.format_exc(limit=3))
            return None, None

    def _feed_status(self, stream, using_ws, fallback_reason=None):
        if stream is None:
            info = {"type": "REST polling", "stale": False, "ups": None, "age": None}
        else:
            st = stream.status()
            info = {"type": "WebSocket" if using_ws else "REST fallback", "stale": bool(st["stale"]),
                    "ups": st["updates_per_sec"], "age": st["fut_age"], "state": st["state"],
                    "reconnects": st["reconnects"], "options": st["options"], "center": st["center"],
                    "ticks_written": st["ticks_written"], "error": st["error"], "reason": fallback_reason}
        info["at"] = time.time()
        self.feed_info = info
        return info

    def _live_loop(self, gen, stop, claude, feed, strat, bridge, profile, rec, stream, wsev, last_ev, day, rep):
        """Every ~2 s: one event from the WebSocket state (or a REST poll as fallback) through every engine."""
        import ws_feed as W
        fails = 0
        using_ws = False
        last_rest = 0.0
        self._feed_status(stream, False)
        while not stop.is_set():
            if not market_open_now():
                self.note("Market closed (15:30 IST): no more live data")
                self._stop_stream(stream)
                self._feed_status(None, False)
                return self._closed_loop(gen, stop, claude, strat, bridge, profile, last_ev, day, "UPSTOX", rep)
            ev = None
            reason = None
            if stream is not None:
                if stream.auth_failed:
                    raise RuntimeError("Upstox token expired or invalid (401). Log in to Upstox again from the "
                                       "sidebar, then press Restart.")
                if stream.healthy():
                    if not using_ws:
                        self.note("WebSocket delivering: order flow from every futures update"
                                  + (" (back from REST fallback)" if last_rest else ""))
                        feed.prev_vol = None             # REST and stream volumes never mixed in one difference
                        using_ws = True
                    ticks = stream.drain_ticks()
                    W.feed_ticks_to_flow(strat.flow, ticks)
                    wsev.refresh_rest()
                    try:
                        ev = wsev.event()
                    except Exception as e:
                        self.note(f"WebSocket event build failed: {e}")
                        self.note(traceback.format_exc(limit=3))
                    if ev is not None:
                        stream.recenter(ev["spot"])
                else:
                    stream.drain_ticks()                 # REST counts this volume: drop the ticks
                    reason = "Feed stale" if stream.stale() else "WebSocket connecting"
                    if using_ws:
                        self.note(f"Feed stale: no futures update for {W.STALE_S:.0f} s; switching to REST "
                                  "polling (the WebSocket keeps retrying in the background)")
                        feed.prev_vol = None
                        using_ws = False
                    if strat.flow:
                        strat.flow.set_tick_mode(False)
            if ev is None:                               # REST: fallback, or the stream had no event this cycle
                try:
                    ev = feed.fetch()
                    fails = 0
                    last_rest = time.time()
                except Exception as e:
                    fails += 1
                    self.note(f"Upstox poll failed: {e}")
                    if fails >= 5 and ("401" in str(e) or "token" in str(e).lower()):
                        raise RuntimeError("Upstox token expired or invalid. Log in again from the sidebar.")
                    self._feed_status(stream, False, reason)
                    stop.wait(feed.poll)
                    continue
                if ev is not None and stream is not None:
                    stream.recenter(ev["spot"])
            self._feed_status(stream, using_ws and ev is not None and ev.get("feed") == "ws", reason)
            if ev:
                if not self._mine(gen):
                    break
                self.polls += 1
                self._tick_profile(profile, ev)
                strat.on_event(ev)
                rec.after_event(strat, profile, ev, source="ws" if ev.get("feed") == "ws" else "live")
                self._publish(strat, ev, "UPSTOX LIVE (WebSocket)" if ev.get("feed") == "ws" else
                              ("UPSTOX LIVE (REST fallback)" if stream is not None else "UPSTOX LIVE"),
                              gen, bridge, profile)
                last_ev = ev
            stop.wait(feed.poll)
        self._set_status(gen, "stopped", "")

    def _closed_loop(self, gen, stop, claude, strat, bridge, profile, last_ev, day, label, rep):
        """After hours / weekend: show the rebuilt session (no live polling) and re-publish every 30 s. When a new
        session opens, start over (restore + backfill + catch up for the new day)."""
        self._set_status(gen, "closed", f"Last session: {day} (closed)" if not rep.missing
                         else f"Last session: {day} (closed; gaps {SS.fmt_runs(rep.missing)})")
        while not stop.is_set():
            if last_ev is not None:
                self._publish(strat, last_ev, f"{label} (last session {day}, closed)", gen, bridge, profile,
                              update_bridge=False)
            if market_open_now() and feeds.today_ist() != day and self._mine(gen):
                self.note("Market open: resuming the new session")
                return self._run_upstox(claude=claude, gen=gen, stop=stop)
            stop.wait(30)
        self._set_status(gen, "stopped", "")

    def _run_offline(self, gen, stop, claude, why):
        """No login / no internet: restore whatever this PC saved for the most recent day."""
        root = os.path.join(self.data_dir, "session")
        day = SS.latest_saved_day(root, feeds.today_ist())
        if day is None:
            raise RuntimeError(f"{why}. No saved session on this PC to show either.")
        self.notice = f"{why}. Showing the data saved on this PC for {day} (no backfill, no live data)."
        self.note(self.notice)
        strat = self._new_strategy(False, live=True)
        pre = self._pre_start(day)
        _, fpath, journal = self._day_files(day)
        self._attach_journal(strat, day, False, "LIVE", display_only=journal is None)
        store = SS.SessionStore(root, day, footprint_path=fpath, note=self.note)   # reads the saved minutes
        if pre:
            store._put = lambda *a, **k: None    # display only: nothing written back
        bridge = self._new_bridge(journal, "LIVE")
        profile = self._new_profile(strat)
        profile.day = day
        profile.source = "saved on this PC (offline)"
        profile.set_history({d: cs for d in MP.cached_days()[-5:] if d < day for cs in [MP.load_day(d)] if cs})
        until = min(feeds.now_ist().replace(second=0, microsecond=0), datetime.combine(day, dtime(15, 30)))
        rep, last_ev = self._resume(gen, stop, strat, profile, bridge, store, until,
                                    lambda need: ({}, ["offline: no backfill"]), "nowhere (offline)",
                                    is_today=(day == feeds.today_ist()))
        rep.problems.append(why)
        self.resume_info = rep.info(None)
        if self._mine(gen):
            self.strat, self.bridge, self.profile, self.store = strat, bridge, profile, store
        if last_ev is None:
            raise RuntimeError(f"{why}. The saved session for {day} has no usable minutes.")
        self._set_status(gen, "offline", f"saved data for {day} only")
        while not stop.is_set():
            self._publish(strat, last_ev, f"SAVED DATA {day} (offline)", gen, bridge, profile, update_bridge=False)
            stop.wait(30)
        self._set_status(gen, "stopped", "")

    # ---- simulator (practice / weekends)
    def _run_sim(self, claude=False, speed=30.0, seed=None, gen=0, stop=None, start_at=None, stop_at=None, **_):
        try:
            day = feeds.today_ist()
            seed = seed if seed is not None else default_sim_seed(day)
            start_at = start_at or dtime(9, 15)
            self.note(f"Simulated market, seed {seed}, {speed:g}x speed, starting at {start_at:%H:%M} "
                      f"(a full day takes {375 / speed:.0f} min)")
            feed = feeds.SimulatedFeed(self.cfg.strategy, seed=seed, day=day)
            store = SS.SessionStore(os.path.join(self.data_dir, "session_SIM"), day, sub=f"seed_{seed}",
                                    note=self.note)
            strat = self._new_strategy(claude, live="footprint_SIM")
            self._attach_journal(strat, day, True, f"SIM-{seed}", display_only=self._pre_start(day))
            if strat.flow:
                strat.flow.log_path = store.footprint_path
            bridge = self._new_bridge(os.path.join(self.data_dir, "trade_triggers_SIM.jsonl"), f"SIM-{seed}")
            bridge.contract = {"name": "Simulator Nifty futures", "key": f"SIM-{seed}", "expiry": None}
            self.instrument = f"Simulator Nifty futures (SIM-{seed})"
            profile = self._new_profile(strat)
            profile.load_simulated(feed.day, feed.prev_close, seed)
            it = iter(feed)
            start_dt = datetime.combine(day, start_at)
            pending = None
            rep = None
            if start_dt > datetime.combine(day, dtime(9, 15)):
                self._set_status(gen, "resuming")
                self.resume_note = f"Resuming the simulated day: fast-forwarding 09:15-{start_at:%H:%M}..."
                agg = R.MinuteAggregator(self.cfg.strategy.flow_bucket_points)
                for ev in it:
                    if stop.is_set():
                        return
                    if ev["ts"] >= start_dt:
                        pending = ev
                        break
                    agg.add(ev)
                sim_min = agg.finish()
                rep, last_ev = self._resume(gen, stop, strat, profile, bridge, store, start_dt,
                                            lambda need: ({t: sim_min[t] for t in need if t in sim_min}, []),
                                            "the simulator")
                if strat.flow:               # the buy/sell classifier carries on exactly where the fast-forward ended
                    f = agg.flow
                    strat.flow.prev_px, strat.flow.prev_bid, strat.flow.prev_ask = f.prev_px, f.prev_bid, f.prev_ask
                    strat.flow.last_side = f.last_side
                self.resume_info = rep.info(f"{start_at:%H:%M}")
                if last_ev is not None:
                    self._publish(strat, last_ev, f"SIMULATOR (seed {seed}, resumed)", gen, bridge, profile,
                                  update_bridge=False)
            if self._mine(gen):
                self.strat, self.bridge, self.profile, self.store = strat, bridge, profile, store
            self._set_status(gen, "simulating", (f"resumed from 09:15, live from {start_at:%H:%M}" if rep else ""))
            rec = _Recorder(store, strat, profile)
            src = f"SIMULATOR (seed {seed}, {speed:g}x)"

            def events():
                if pending is not None:
                    yield pending
                yield from it

            for ev in events():
                if stop.is_set() or (stop_at is not None and ev["ts"] >= stop_at):
                    break
                strat.on_event(ev)
                self._tick_profile(profile, ev)
                rec.after_event(strat, profile, ev, source="sim")
                if self._mine(gen):
                    self.polls += 1
                self._publish(strat, ev, src, gen, bridge, profile)
                stop.wait(feed.step / max(speed, 0.1))
            store.flush(5.0)
            self._set_status(gen, "stopped" if stop.is_set() else "simulation finished")
        except Exception as e:
            if self._mine(gen):
                self.error = str(e)
                self.status = "error"
                self.note("ERROR: " + str(e))
                self.note(traceback.format_exc(limit=3))
