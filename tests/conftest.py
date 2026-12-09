"""Guard: no test may create or change the kill-switch / manual-exit state in the REAL data folder (it acts on the
live desk: a stray data/trade_block.json would block today's trades, a stray command could close a real paper
trade). Tests use temporary folders. (A running desk's heartbeat in desk_commands.sqlite is not a change.)"""
import os
import sqlite3

import pytest

_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _stamp():
    p = os.path.join(_DATA, "trade_block.json")
    block = os.path.getmtime(p) if os.path.exists(p) else None
    db = os.path.join(_DATA, "desk_commands.sqlite")
    cmds = None
    if os.path.exists(db):
        try:
            with sqlite3.connect(db, timeout=5) as c:
                cmds = c.execute("SELECT COUNT(*) FROM commands").fetchone()[0]
        except sqlite3.Error:
            cmds = None
    return {"trade_block.json": block, "desk_commands.sqlite commands": cmds}


@pytest.fixture(autouse=True)
def _real_data_untouched():
    before = _stamp()
    yield
    after = _stamp()
    changed = [k for k in before if before[k] != after[k]]
    assert not changed, f"a test wrote to the real data folder: {changed}"
