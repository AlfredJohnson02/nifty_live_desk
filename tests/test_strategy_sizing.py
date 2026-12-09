"""Engine A position sizing (strategy_sizing.py): lots for ~Rs 50,000 a trade within a 5% / 10% band, lot size 65.
Run:  python -m pytest tests/test_strategy_sizing.py -q"""
import os
import sys
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import strategy_sizing as SZ
from config import StrategyConfig
from triggers import TriggerConfig, estimate_charges


def cfg(buffer=10.0, allow=False, capital=50_000):
    return replace(StrategyConfig(), capital_per_trade=capital, capital_buffer_pct=buffer, allow_one_lot_over_cap=allow,
                   lot_size=65)


@pytest.mark.parametrize("premium,lots,capital,flag", [
    (150, 5, 48_750, None),
    (181.10, 4, 47_086, None),
    (250, 3, 48_750, None),
    (300, 2, 39_000, SZ.FLAG_BELOW),
])
def test_examples_10pct(premium, lots, capital, flag):
    z = SZ.size(premium, cfg(10))
    assert (z["lots"], z["qty"], round(z["capital_used"]), z["flag"]) == (lots, lots * 65, capital, flag)
    assert z["skip_reason"] is None


def test_900_is_skipped():
    z = SZ.size(900, cfg(10))
    assert z["lots"] == 0 and z["qty"] == 0 and "above the Rs 55,000 limit" in z["skip_reason"]


def test_band():
    assert SZ.band(cfg(10)) == (45_000, 55_000)
    assert SZ.band(cfg(5)) == (47_500, 52_500)


def test_buffer_5pct():
    c = cfg(5)
    assert SZ.size(150, c)["lots"] == 5                                   # 48,750 inside 47,500-52,500
    z = SZ.size(181.10, c)                                                # 4 lots = 47,086 < 47,500: flagged
    assert z["lots"] == 4 and z["flag"] == SZ.FLAG_BELOW
    assert SZ.size(800, c)["lots"] == 1                                   # 52,000 fits
    assert SZ.size(846, c)["lots"] == 0                                   # 54,990 > 52,500: skipped at 5%...
    assert SZ.size(846, cfg(10))["lots"] == 1                             # ...but fits at 10% (55,000)


def test_allow_one_lot_over_cap():
    z = SZ.size(900, cfg(10, allow=True))
    assert (z["lots"], z["qty"], z["capital_used"], z["flag"], z["skip_reason"]) == (1, 65, 58_500, SZ.FLAG_OVER, None)
    assert SZ.size(900, cfg(10, allow=False))["lots"] == 0
    assert SZ.size(150, cfg(10, allow=True))["flag"] is None              # only for a single over-sized lot


def test_pnl():
    p = SZ.pnl(150, 180, 325, 48_750, 15)
    ch = estimate_charges(150, 180, 325, TriggerConfig())["total"]
    assert p["gross"] == 9_750 and p["charges"] == round(ch, 2)
    assert p["net"] == round(9_750 - ch, 2) and p["r_multiple"] == 2.0
    assert p["return_on_capital"] == round(p["net"] / 48_750, 4)
    assert SZ.pnl(150, None, 325, 48_750, 15)["net"] is None


def test_strategy_skips_when_one_lot_is_too_expensive():
    """A cap so small that 1 lot never fits: Engine A takes no trade and records SKIPPED with the reason."""
    from datetime import date
    import feeds
    from alerts import Alerter
    from config import Config
    from strategy import LiveStrategy
    c = Config()
    c.alerts.dry_run = True
    c.strategy.capital_per_trade = 1_000
    seen = []
    s = LiveStrategy(c.strategy, Alerter(c.alerts, 65, quiet=True))
    s.on_trade = lambda kind, plan, ts, origin, **kw: seen.append((kind, kw.get("reason")))
    for ev in feeds.SimulatedFeed(c.strategy, seed=11, day=date(2026, 12, 2)):
        s.on_event(ev)
    assert not s.trades
    skips = [r for k, r in seen if k == "SKIPPED"]
    assert skips and all("above the Rs 1,100 limit" in r for r in skips)
