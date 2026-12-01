"""Background data collector used by the dashboard (one process does everything).

It runs in a thread inside the Streamlit app:  poll Upstox (or the simulator) -> rules engine + order flow
-> optional Claude review -> alerts -> a fresh `state` dict that the page displays.
Only one collector exists per app, however many browser tabs are open.
"""
import os
import threading
import time
import traceback
from datetime import datetime

import feeds
import state as STATE
import strategy as S
from alerts import Alerter
from config import Config
from trigger_bridge import TriggerBridge, JOURNAL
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
class Collector:
    def __init__(self):
        self.cfg = Config()
        self.state = None
        self.status = "stopped"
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
        self._trig_err = None

    # ---- control
    # Every Start begins a new "run" with its own stop flag. Stop (or a restart with another source) takes effect
    # at once on the page: an old thread may still be finishing an Upstox request or a Claude call, but it can no
    # longer publish or change the status, and it exits on its own.
    def running(self):
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self, source="upstox", claude=False, speed=30.0, seed=None):
        if self.running():
            self.stop()
        self._gen += 1
        self._stop = threading.Event()
        self.error, self.polls, self.state, self.log = None, 0, None, []
        self.source = source
        self.status = "starting"
        target = self._run_upstox if source == "upstox" else self._run_sim
        self._thread = threading.Thread(target=target, daemon=True,
                                        kwargs={"claude": claude, "speed": speed, "seed": seed,
                                                "gen": self._gen, "stop": self._stop})
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._gen += 1                      # anything the old thread still produces is ignored
        self.status = "stopped"

    def _mine(self, gen):
        return gen == self._gen

    def _set_status(self, gen, status):
        if self._mine(gen):
            self.status = status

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
        return S.LiveStrategy(self.cfg.strategy, self.alerter, analyst=analyst,
                              review_every_min=self.cfg.analyst.review_every_min, flow_log=live)

    def _new_bridge(self, journal):
        return TriggerBridge(self.trigger_cfg, journal_path=journal, strike_step=self.cfg.strategy.strike_step,
                             note=self.note)

    def _publish(self, strat, ev, source, gen, bridge=None):
        if not self._mine(gen):
            return
        st = STATE.build(strat, ev, self.cfg.strategy, source, self.alerter)
        if bridge is not None:
            try:
                st["triggers"] = bridge.update(strat, ev)
                self._trig_err = None
            except Exception as e:             # the trigger engine must never stop the desk
                if str(e) != self._trig_err:
                    self._trig_err = str(e)
                    self.note(f"Trade triggers error: {e}")
                    self.note(traceback.format_exc(limit=3))
        if not self._mine(gen):
            return
        self.state = st
        try:
            STATE.publish(st)          # also saved to data/live_state.json (for other tools / later analysis)
        except OSError:
            pass

    # ---- Upstox
    def _run_upstox(self, claude=False, gen=0, stop=None, **_):
        try:
            token = saved_token(self.cfg)
            if not token:
                raise RuntimeError("No Upstox token for today. Use 'Log in to Upstox' in the sidebar first.")
            self._set_status(gen, "connecting")
            self.note("Connecting to Upstox (downloading the instrument list, ~10 s)...")
            feed = feeds.UpstoxFeed(self.cfg.strategy, token)
            self.note(f"Connected. Option expiry {feed.expiry}, futures {feed.fut_key}")
            strat = self._new_strategy(claude, live=True)
            bridge = self._new_bridge(JOURNAL)
            bridge.load_upstox(feed, token)
            if self._mine(gen):
                self.strat, self.bridge = strat, bridge
            fails = 0
            while not stop.is_set():
                live = market_open_now()
                try:
                    ev = feed.fetch()
                    fails = 0
                except Exception as e:
                    fails += 1
                    self.note(f"Upstox poll failed: {e}")
                    if fails >= 5 and ("401" in str(e) or "token" in str(e).lower()):
                        raise RuntimeError("Upstox token expired or invalid. Log in again from the sidebar.")
                    time.sleep(feed.poll)
                    continue
                if ev:
                    if not self._mine(gen):
                        break
                    self.polls += 1
                    if live:
                        self._set_status(gen, "live")
                        strat.on_event(ev)
                        self._publish(strat, ev, "UPSTOX LIVE", gen, bridge)
                    else:
                        # market closed: show the latest data without feeding the rules (keeps the opening range clean)
                        self._set_status(gen, "market closed (latest data)")
                        snap = self._new_strategy(False, live=False)
                        snap.on_event(ev)
                        self._publish(snap, ev, "UPSTOX (market closed)", gen)
                stop.wait(feed.poll if live else 30)
            self._set_status(gen, "stopped")
        except Exception as e:
            if self._mine(gen):
                self.error = str(e)
                self.status = "error"
                self.note("ERROR: " + str(e))
                self.note(traceback.format_exc(limit=3))

    # ---- simulator (practice / weekends)
    def _run_sim(self, claude=False, speed=30.0, seed=None, gen=0, stop=None, **_):
        try:
            seed = seed if seed is not None else int(time.time()) % 1000
            self.note(f"Simulated market, seed {seed}, {speed:g}x speed (a full day takes {375 / speed:.0f} min)")
            feed = feeds.SimulatedFeed(self.cfg.strategy, seed=seed, day=feeds.today_ist())
            strat = self._new_strategy(claude, live="footprint_SIM")
            bridge = self._new_bridge("data/trade_triggers_SIM.jsonl")     # practice journal kept separate
            if self._mine(gen):
                self.strat, self.bridge = strat, bridge
            self._set_status(gen, "simulating")
            for ev in feed:
                if stop.is_set():
                    break
                strat.on_event(ev)
                if self._mine(gen):
                    self.polls += 1
                self._publish(strat, ev, f"SIMULATOR (seed {seed}, {speed:g}x)", gen, bridge)
                stop.wait(feed.step / max(speed, 0.1))
            self._set_status(gen, "stopped" if stop.is_set() else "simulation finished")
        except Exception as e:
            if self._mine(gen):
                self.error = str(e)
                self.status = "error"
                self.note("ERROR: " + str(e))
                self.note(traceback.format_exc(limit=3))
