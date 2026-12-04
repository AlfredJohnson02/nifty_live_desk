"""reset_history.py, run on a temporary copy of a project folder (never the real data/):
  * a dry run (anything but RESET typed) deletes nothing;
  * a reset backs everything up first (the zip holds every removed file), removes the history paths, keeps
    .upstox_token / data/profile_history / .streamlit / code, and writes data/history_start.json;
  * if the backup fails nothing is deleted; a running desk (port in use) stops the script;
  * the History data functions ignore anything dated before start_date, and the tab shows "No history yet";
  * --restore puts the files back (and refuses to overwrite newer files without --force).
Run:  python -m pytest tests/test_reset_history.py -q"""
import json
import os
import socket
import sys
import tempfile
import zipfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import history_store as HS
import paper_results as PR
import reset_history as RH
from test_history import DAY_A, DAY_B, DAY_C, NOW, journal_3_days, sig, write

KEEP = {".upstox_token": "secret-token", ".streamlit/config.toml": "[theme]\n", "app.py": "# code\n",
        "requirements.txt": "streamlit\n", "data/profile_history/2026-12-03.json": "[1, 2, 3]",
        "tests/test_x.py": "# test\n", "backups/old.zip": "not really a zip"}
REMOVE = {"data/daily_results.csv": "date,session,net\n2026-12-03,LIVE,100\n",
          "data/daily_results_SIM.csv": "date,session,net\n2026-12-03,SIM-1,5\n",
          "data/session/2026-12-03/minutes.jsonl": "{}\n", "data/session_SIM/2026-12-03/seed_1/minutes.jsonl": "{}\n",
          "data/footprint_2026-12-03.csv": "bar\n", "data/footprint_SIM_2026-12-03.csv": "bar\n",
          "data/live_state.json": "{}", "claude_log.jsonl": "{}\n", "data/trade_triggers_SIM.jsonl": "{}\n"}


def _put(root, files):
    for rel, text in files.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)


def _project():
    root = tempfile.mkdtemp()
    _put(root, KEEP)
    _put(root, REMOVE)
    data = os.path.join(root, "data")
    journal_3_days(data)                                     # data/trade_triggers.jsonl, 3 days of trades
    HS.ensure_archives(data, "LIVE", now=NOW)                # data/history/<day>/...
    return root


def _snapshot(root):
    out = {}
    for dp, _, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root).replace(os.sep, "/")] = f.read()
    return out


def test_dry_run_deletes_nothing():
    root = _project()
    before = _snapshot(root)
    items = RH.plan(root)
    listed = {f.replace(os.sep, "/") for it in items for f in it["files"]}
    assert "data/trade_triggers.jsonl" in listed and any(f.startswith("data/history/") for f in listed)
    assert not any(k in listed for k in KEEP), "protected files never listed"
    assert "Total:" in RH.describe(items)
    for answer in ("", "no", "reset", " RESE"):
        assert RH.main([], root=root, ask=lambda _: answer, check_running=False) == 1
    assert _snapshot(root) == before
    assert not os.path.exists(os.path.join(root, "backups", "history_backup")), "no backup either"


def test_reset_backs_up_then_removes():
    root = _project()
    before = _snapshot(root)
    to_remove = {f.replace(os.sep, "/") for it in RH.plan(root) for f in it["files"]}
    assert RH.main([], root=root, ask=lambda _: "RESET", check_running=False) == 0
    after = _snapshot(root)
    zips = [f for f in os.listdir(os.path.join(root, "backups")) if f.startswith("history_backup_")]
    assert len(zips) == 1 and zips[0].endswith(".zip")
    with zipfile.ZipFile(os.path.join(root, "backups", zips[0])) as z:
        assert set(z.namelist()) == to_remove
        for n in z.namelist():
            assert z.read(n) == before[n], n
    assert not (to_remove & set(after)), "removed paths are gone"
    for gone in ("data/history", "data/session", "data/history_SIM", "data/session_SIM"):
        assert not os.path.exists(os.path.join(root, gone))
    for rel in KEEP:
        assert after[rel] == before[rel], f"{rel} untouched"
    start = json.load(open(os.path.join(root, "data", "history_start.json"), encoding="utf-8"))
    assert start["start_date"] == RH.now_ist().date().isoformat()
    assert start["backup"].replace(os.sep, "/").startswith("backups/history_backup_")
    assert datetime.fromisoformat(start["reset_at"]).utcoffset().total_seconds() == 5.5 * 3600
    assert RH.plan(root) == [], "nothing left to reset"


def test_failed_backup_deletes_nothing(monkeypatch):
    root = _project()
    before = _snapshot(root)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(RH, "backup", boom)
    assert RH.main([], root=root, ask=lambda _: "RESET", check_running=False) == 1
    assert _snapshot(root) == before
    assert not os.path.exists(os.path.join(root, "data", "history_start.json"))


def test_refuses_while_desk_runs(capsys):
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        assert RH.desk_running(ports=(srv.getsockname()[1],))
    root = _project()
    before = _snapshot(root)
    orig = RH.desk_running
    try:
        RH.desk_running = lambda **k: True
        assert RH.main([], root=root, ask=lambda _: "RESET") == 2
    finally:
        RH.desk_running = orig
    assert RH.RUNNING_MSG in capsys.readouterr().out
    assert _snapshot(root) == before


def _start(data, day):
    with open(os.path.join(data, "history_start.json"), "w", encoding="utf-8") as f:
        json.dump({"start_date": day, "reset_at": f"{day}T09:00:00+05:30", "backup": None}, f)


def test_history_ignores_days_before_start_date():
    d = tempfile.mkdtemp()
    journal_3_days(d)
    with open(os.path.join(d, "daily_results.csv"), "w", encoding="utf-8") as f:
        f.write(f"date,session,net\n{DAY_A},LIVE,1\n{DAY_B},LIVE,2\n{DAY_C},LIVE,3\n")
    HS.ensure_archives(d, "LIVE", now=NOW)
    assert HS.list_days(d, "LIVE") == [DAY_C, DAY_B, DAY_A]
    _start(d, DAY_C)                                    # e.g. old files restored by mistake after a reset
    assert HS.start_date(d) == DAY_C
    assert HS.list_days(d, "LIVE") == [DAY_C]
    assert set(HS.read_events(os.path.join(d, "trade_triggers.jsonl"))) == {DAY_C}
    data = HS.load_all(d, "LIVE")
    assert [s["date"] for s in data["days"]] == [DAY_C]
    assert {t["date"] for t in data["trades"] + data["signals"]} <= {DAY_C}
    assert [r["date"] for r in PR.read_daily_csv(os.path.join(d, "daily_results.csv"))] == [DAY_C]
    # a fresh folder with only the start file: nothing to archive, nothing to show
    e = tempfile.mkdtemp()
    write(os.path.join(e, "trade_triggers.jsonl"), [sig(DAY_B, "10:00", "S1 ORB breakout", net=500.0)])
    _start(e, DAY_C)
    assert HS.ensure_archives(e, "LIVE", now=NOW) == [] and HS.load_all(e, "LIVE")["days"] == []


def test_history_tab_no_history_yet():
    from streamlit.testing.v1 import AppTest
    d = tempfile.mkdtemp()
    _start(d, "2026-12-04")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(tempfile.mkdtemp(), "app.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"import sys\nsys.path.insert(0, {repo!r})\nimport history_view\nhistory_view.inject_css()\n"
                f"history_view.render({d!r})\n")
    at = AppTest.from_file(script, default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [i.value for i in at.info][0].startswith("No history yet: started fresh on 04 Dec 2026.")
    dl = [b for b in at.get("download_button")]
    assert dl and all(b.proto.disabled for b in dl), "downloads disabled until there is data"
    assert all(b.disabled for b in at.button), "zip disabled too"
    assert "ALL DAYS" not in " ".join(m.value for m in at.markdown)


def test_restore_brings_files_back():
    root = _project()
    before = _snapshot(root)
    res = RH.reset(root)
    zp = res["backup"]
    # a file written after the reset that the backup also holds: refused without --force
    _put(root, {"data/daily_results.csv": "date,session,net\n2026-12-04,LIVE,9\n"})
    later = datetime.now().timestamp() + 120
    os.utime(os.path.join(root, "data", "daily_results.csv"), (later, later))
    assert RH.main(["--restore", zp], root=root, ask=lambda _: "RESTORE", check_running=False) == 1
    assert open(os.path.join(root, "data", "daily_results.csv"), encoding="utf-8").read().endswith("2026-12-04,LIVE,9\n")
    assert os.path.exists(os.path.join(root, "data", "history_start.json")), "nothing changed"
    assert RH.main(["--restore", zp], root=root, ask=lambda _: "no", check_running=False) == 1
    assert RH.main(["--restore", zp, "--force"], root=root, ask=lambda _: "RESTORE", check_running=False) == 0
    after = _snapshot(root)
    for rel, data in before.items():
        assert after.get(rel) == data, rel
    assert not os.path.exists(os.path.join(root, "data", "history_start.json"))
    assert HS.list_days(os.path.join(root, "data"), "LIVE") == [DAY_C, DAY_B, DAY_A]


# ------------------------------------------------------------------------------------------------ old data never returns
def _signal(day):
    import triggers as T
    from datetime import datetime as dt
    return T.Signal(id=f"{day.replace('-', '')}-1000-S1", strategy="S1 ORB breakout", direction="LONG",
                    created=dt.fromisoformat(f"{day}T10:00:00"), fut_entry=24000, fut_stop=23980, fut_t1=24040,
                    fut_t2=24060, spot_entry=23950, spot_stop=23930, spot_t1=23990, basis=50, score=70,
                    reasons=["test"])


def test_journal_writer_refuses_pre_start_dates():
    import triggers as T
    d = tempfile.mkdtemp()
    _start(d, "2026-12-04")
    journal = os.path.join(d, "trade_triggers.jsonl")
    eng = T.TriggerEngine(T.TriggerConfig(), journal_path=journal)
    eng._log("SIGNAL", _signal("2026-12-03"))                  # yesterday: dropped
    assert not os.path.exists(journal)
    eng._log("SIGNAL", _signal("2026-12-04"))                  # today: written
    lines = open(journal, encoding="utf-8").read().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["created"].startswith("2026-12-04")
    # daily results and archives refuse the old day too
    PR.write_daily_row(os.path.join(d, "daily_results.csv"), {"date": "2026-12-03", "session": "LIVE", "net": 5})
    assert not os.path.exists(os.path.join(d, "daily_results.csv"))
    import pytest
    with pytest.raises(ValueError):
        HS.build_day(os.path.join(d, "history"), "2026-12-03", [], "LIVE")
    assert not os.path.exists(os.path.join(d, "history", "2026-12-03"))


def test_catch_up_of_a_pre_start_day_writes_nothing():
    """After hours the desk shows the last session (here 2 Dec, before the 4 Dec start): display only."""
    from datetime import date
    import collector as C
    import feeds
    import resume as R
    import session_store as SS
    root = tempfile.mkdtemp()
    data = os.path.join(root, "data")
    os.makedirs(data)
    _start(data, "2026-12-04")
    col = C.Collector()
    col.data_dir = data
    day = date(2026, 12, 2)
    sroot, fpath, journal = col._day_files(day)
    assert journal is None and not sroot.startswith(data) and not fpath.startswith(data)
    assert col.notice.startswith("Before your history start date: not saved")
    strat = col._new_strategy(False, live=True)
    store = SS.SessionStore(sroot, day, footprint_path=fpath, note=lambda m: None)
    strat.flow.log_path = store.footprint_path
    bridge = col._new_bridge(journal)
    agg = R.MinuteAggregator(5.0)
    for ev in feeds.SimulatedFeed(col.cfg.strategy, seed=11, day=day):
        agg.add(ev)
    R.catch_up(SS.merge_minutes({}, agg.finish()), strat, None, bridge, store)
    store.flush(2.0)
    assert bridge.engine.signals, "the old day is still shown (signals found)"
    assert sorted(os.listdir(data)) == ["history_start.json"], os.listdir(data)
    # today is saved normally
    _, fp_today, j_today = col._day_files(date(2026, 12, 4))
    assert j_today == os.path.join(data, "trade_triggers.jsonl") and fp_today.startswith(data)


def test_paths_are_absolute_and_the_same_from_any_folder():
    import subprocess
    code = ("import paths, trigger_bridge, state, claude_analyst, market_profile, collapse, collector, reset_history;"
            "c = collector.Collector();"
            "print('|'.join([paths.DATA_DIR, trigger_bridge.JOURNAL, state.STATE_PATH, market_profile.HISTORY_DIR,"
            " collapse.PREFS_PATH, c.data_dir, reset_history.ROOT,"
            " claude_analyst.ClaudeAnalyst.__init__.__defaults__[-1]]))")
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    outs = []
    for cwd in (repo, tempfile.mkdtemp(), os.path.dirname(repo)):
        r = subprocess.run([sys.executable, "-c", code], cwd=cwd, capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": repo})
        assert r.returncode == 0, r.stderr
        outs.append(r.stdout.strip().splitlines()[-1])
    assert outs[0] == outs[1] == outs[2]
    parts = outs[0].split("|")
    assert all(os.path.isabs(p) for p in parts), parts
    assert parts[0] == os.path.join(repo, "data") and parts[6] == repo


def test_desk_lock_blocks_the_reset():
    import collector as C
    import paths as P
    root = _project()
    data = os.path.join(root, "data")
    assert not RH.desk_running(ports=(), root=root)
    col = C.Collector()
    col.data_dir = data
    P.write_lock(data)                                        # what Collector.start does
    assert P.lock_holder(data) == os.getpid() and RH.desk_running(ports=(), root=root)
    col.stop()                                                # removes it
    assert P.lock_holder(data) is None and not RH.desk_running(ports=(), root=root)
    with open(P.lock_path(data), "w") as f:                   # a stale lock from a crashed run: ignored
        json.dump({"pid": 999999}, f)
    assert not RH.desk_running(ports=(), root=root)


def test_reset_also_removes_ui_prefs():
    root = _project()
    _put(root, {"data/ui_prefs.json": "{}"})
    RH.reset(root)
    assert not os.path.exists(os.path.join(root, "data", "ui_prefs.json"))
