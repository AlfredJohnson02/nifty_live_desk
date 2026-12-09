"""Reload the DISPLAY modules whose source changed after this app process started.

Why: with runOnSave = false a long-running app keeps the modules it imported at start. After an update, a newly
imported module (e.g. candle_chart.py) can then call an old one (livechart.render without `extra`) and fail, and the
chart server thread keeps answering with old code. app.py calls reload_changed() on every full run.

Only chart / view modules are reloaded (WHITELIST). The engine, feeds, collector, journals and triggers are never
touched: their running objects keep their code until the app is restarted. A reloaded livechart replaces its old
chart server by itself (livechart.SERVER_VERSION).
"""
import importlib
import os
import sys
import time

WHITELIST = ("charts", "strategy_charts", "trades_core", "trades_charts", "footprint_chart", "orderflow_chart",
             "candle_chart", "chart_controls", "strategy_view", "history_view", "history_dashboard",
             "trades_live_view", "trades_history_view", "trigger_trades", "trigger_history_view", "footprint_view",
             "livechart", "triggers_view", "paper_exit")


def _process_start() -> float:
    try:
        import psutil
        return psutil.Process(os.getpid()).create_time()
    except Exception:
        return getattr(sys, "_desk_first_seen", None) or setattr(sys, "_desk_first_seen", time.time()) or \
            sys._desk_first_seen


def reload_changed(names=WHITELIST) -> list:
    """Reload (in import order) whitelisted modules whose file changed after the process started and that were not
    reloaded since that change. Returns the reloaded module names. Never raises."""
    done = getattr(sys, "_desk_reloaded", None)
    if done is None:
        done = sys._desk_reloaded = {}
    started = _process_start()
    out = []
    for name in [n for n in list(sys.modules) if n in names]:
        mod = sys.modules.get(name)
        path = getattr(mod, "__file__", None)
        try:
            mt = os.path.getmtime(path)
        except (TypeError, OSError):
            continue
        if mt <= started or done.get(name) == mt:
            continue
        try:
            importlib.reload(mod)
            out.append(name)
        except Exception as e:
            print(f"[devreload] {name}: {e}")
        done[name] = mt
    if out:
        print(f"[devreload] reloaded {', '.join(out)}")
    return out
