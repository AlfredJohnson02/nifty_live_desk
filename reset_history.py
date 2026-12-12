"""Reset the Live Desk's paper-trading history so the test starts fresh from today (after a backup).

    .venv\\Scripts\\python.exe reset_history.py                    show what would be removed, type RESET to go on
    .venv\\Scripts\\python.exe reset_history.py --restore backups\\history_backup_<...>.zip [--force]

What is removed (after zipping it into backups/history_backup_<YYYY-MM-DD_HHMM>.zip):
  data/trade_triggers.jsonl, data/trade_triggers_SIM.jsonl   trigger signals, paper trades, Taken/Skipped notes
  data/history/, data/history_SIM/                            per-day archives (History tab)
  data/strategy_journal.jsonl, data/strategy_journal_SIM.jsonl   Engine A (Trades & Claude) trade journal
  data/strategy_history/, data/strategy_history_SIM/          Engine A per-day archives
  data/daily_results.csv, data/daily_results_SIM.csv          one row per day
  data/session/, data/session_SIM/                            saved minute data
  data/footprint_*.csv                                        old order-flow files (live and SIM)
  data/ticks/                                                 raw WebSocket ticks (parquet, ws_feed.py)
  data/live_state.json                                        the last published desk state
  claude_log.jsonl                                            Claude's past views
Never touched: .upstox_token, config files, .streamlit/, code, tests, requirements, backups/, data/profile_history/.
Then data/history_start.json = {"start_date", "reset_at", "backup"}: the app ignores anything dated earlier.

Standard library only (works with a bare .venv). The app's sidebar button calls the same functions.
"""
import argparse
import glob
import json
import os
import shutil
import socket
import sys
import zipfile
from datetime import datetime, timedelta, timezone

import paths as P

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = str(P.ROOT)                # absolute project folder (paths.py), whatever the working directory
START_FILE = P.START_FILE_NAME
RUNNING_MSG = "Stop the Live Desk first (close the PowerShell window running it), then run this again."
# never removed, whatever a pattern says (checked on every path)
PROTECTED = (".upstox_token", ".env", "secrets.toml")
PROTECTED_DIRS = (".streamlit", "backups", os.path.join("data", "profile_history"), ".git", ".venv", "tests")

# relative to the project folder; directories end with "/"
TARGETS = [
    "data/trade_triggers.jsonl", "data/trade_triggers_SIM.jsonl",
    "data/history/", "data/history_SIM/",
    "data/strategy_journal.jsonl", "data/strategy_journal_SIM.jsonl",
    "data/strategy_history/", "data/strategy_history_SIM/",
    "data/daily_results.csv", "data/daily_results_SIM.csv",
    "data/session/", "data/session_SIM/",
    "data/footprint_*.csv",
    "data/ticks/",
    "data/live_state.json", "data/live_state.json.tmp",
    "data/ui_prefs.json", "data/ui_prefs.json.tmp",
    "data/*.tmp", "data/history/*.tmp",
    "claude_log.jsonl",
]


def now_ist():
    return datetime.now(IST)


def _protected(rel):
    rel = os.path.normpath(rel)
    if os.path.basename(rel) in PROTECTED:
        return True
    return any(rel == d or rel.startswith(d + os.sep) for d in map(os.path.normpath, PROTECTED_DIRS))


def plan(root=ROOT):
    """What a reset would remove: [{"path": rel, "kind": "file"|"dir", "files": [rel...], "bytes": n}, ...]."""
    out = []
    for t in TARGETS:
        is_dir = t.endswith("/")
        pattern = os.path.join(root, t.rstrip("/"))
        for full in sorted(glob.glob(pattern)):
            rel = os.path.relpath(full, root)
            if _protected(rel):
                continue
            if is_dir and os.path.isdir(full):
                files = []
                for dp, _, fns in os.walk(full):
                    files += [os.path.relpath(os.path.join(dp, f), root) for f in fns]
                files = [f for f in sorted(files) if not _protected(f)]
                out.append({"path": rel, "kind": "dir", "files": files,
                            "bytes": sum(os.path.getsize(os.path.join(root, f)) for f in files)})
            elif not is_dir and os.path.isfile(full):
                out.append({"path": rel, "kind": "file", "files": [rel], "bytes": os.path.getsize(full)})
    return out


def _size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024


def describe(items):
    if not items:
        return "Nothing to remove: no trade history found."
    lines = []
    for it in items:
        if it["kind"] == "dir":
            lines.append(f"  {it['path']}{os.sep}  ({len(it['files'])} files, {_size(it['bytes'])})")
        else:
            lines.append(f"  {it['path']}  ({_size(it['bytes'])})")
    n = sum(len(it["files"]) for it in items)
    b = sum(it["bytes"] for it in items)
    lines.append(f"  Total: {n} files, {_size(b)}")
    return "\n".join(lines)


def desk_running(ports=(8501, 8502), root=None):
    """True if a collector holds data/desk.lock (live process), or the Streamlit app (8501) or its chart server
    (8502) answers on this PC."""
    if P.lock_holder(os.path.join(root or ROOT, "data")):
        return True
    for p in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", p)) == 0:
                return True
    return False


def backup(items, root=ROOT, when=None):
    """Zip every file of the plan into backups/history_backup_<YYYY-MM-DD_HHMM>.zip. Returns the zip path.
    Raises if anything can't be written or read back (then nothing must be deleted)."""
    when = when or now_ist()
    bdir = os.path.join(root, "backups")
    os.makedirs(bdir, exist_ok=True)
    path = os.path.join(bdir, f"history_backup_{when:%Y-%m-%d_%H%M}.zip")
    k = 1
    while os.path.exists(path):
        path = os.path.join(bdir, f"history_backup_{when:%Y-%m-%d_%H%M}_{k}.zip")
        k += 1
    files = [f for it in items for f in it["files"]]
    tmp = path + ".part"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(os.path.join(root, f), f.replace(os.sep, "/"))
        with zipfile.ZipFile(tmp) as z:                         # verify before anything is deleted
            names = set(z.namelist())
            if z.testzip() is not None or any(f.replace(os.sep, "/") not in names for f in files):
                raise RuntimeError("the backup zip could not be verified")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return path


def write_start(root=ROOT, backup_path=None, when=None):
    when = when or now_ist()
    d = {"start_date": when.date().isoformat(), "reset_at": when.isoformat(timespec="seconds"),
         "backup": os.path.relpath(backup_path, root) if backup_path else None}
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    with open(os.path.join(root, "data", START_FILE), "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    return d


def remove(items, root=ROOT):
    """Delete the plan's paths. Returns a list of problems (empty = all removed)."""
    problems = []
    for it in items:
        full = os.path.join(root, it["path"])
        try:
            if it["kind"] == "dir":
                shutil.rmtree(full)
            else:
                os.remove(full)
        except FileNotFoundError:
            pass
        except OSError as e:
            problems.append(f"{it['path']}: {e}")
    return problems


def reset(root=ROOT, when=None):
    """Back up, then delete, then write data/history_start.json. Returns {"removed", "files", "backup", "start",
    "problems"}. If the backup fails this raises and nothing is deleted."""
    when = when or now_ist()
    items = plan(root)
    bpath = backup(items, root, when) if items else None
    problems = remove(items, root)
    start = write_start(root, bpath, when)
    return {"removed": [it["path"] for it in items], "files": sum(len(it["files"]) for it in items),
            "backup": bpath, "start": start, "problems": problems}


def restore(zip_path, root=ROOT, force=False):
    """Put a backup's files back and remove data/history_start.json. Refuses (returns the list of conflicts, nothing
    written) when a file on disk is newer than the backed-up copy, unless force=True."""
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        newer = []
        for i in infos:
            dest = os.path.join(root, *i.filename.split("/"))
            if _protected(os.path.relpath(dest, root)):
                raise RuntimeError(f"refusing to restore a protected path: {i.filename}")
            if os.path.exists(dest):
                zipped = datetime(*i.date_time).timestamp()
                if os.path.getmtime(dest) > zipped + 2:
                    newer.append(i.filename)
        if newer and not force:
            return {"restored": 0, "newer": newer}
        for i in infos:
            dest = os.path.join(root, *i.filename.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with z.open(i) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            t = datetime(*i.date_time).timestamp()
            os.utime(dest, (t, t))
    sf = os.path.join(root, "data", START_FILE)
    if os.path.exists(sf):
        os.remove(sf)
    return {"restored": len(infos), "newer": newer}


# ------------------------------------------------------------------------------------------------ command line
def main(argv=None, root=ROOT, ask=input, check_running=True):
    ap = argparse.ArgumentParser(description="Back up and reset the Live Desk's paper-trading history.")
    ap.add_argument("--restore", metavar="ZIP", help="put a backup's files back")
    ap.add_argument("--force", action="store_true", help="with --restore: overwrite files newer than the backup")
    a = ap.parse_args(argv)
    if check_running and desk_running(root=root):
        print(RUNNING_MSG)
        return 2
    if a.restore:
        zp = a.restore if os.path.isabs(a.restore) else os.path.join(root, a.restore)
        if not os.path.isfile(zp):
            print(f"Backup not found: {a.restore}")
            return 1
        with zipfile.ZipFile(zp) as z:
            n = len([i for i in z.infolist() if not i.is_dir()])
        print(f"Restore {n} files from {zp} into {root}")
        print("This also removes data/history_start.json (the app shows all dates again).")
        if ask("Type RESTORE to confirm: ").strip() != "RESTORE":
            print("Cancelled. Nothing changed.")
            return 1
        res = restore(zp, root, force=a.force)
        if res["newer"] and not a.force:
            print("Not restored: these files on disk are newer than the backup (use --force to overwrite):")
            print("\n".join("  " + f for f in res["newer"][:30]))
            return 1
        print(f"Restored {res['restored']} files. Start the Live Desk again.")
        return 0

    items = plan(root)
    today = now_ist().date().isoformat()
    print("Reset the Live Desk history. These will be BACKED UP, then REMOVED:")
    print(describe(items))
    print("Kept: .upstox_token, config files, .streamlit/, the code, tests, requirements, backups/, "
          "data/profile_history/ (market data for the Market Profile).")
    print(f"After the reset the History tab starts from {today}.")
    if ask("Type RESET to confirm (anything else cancels): ").strip() != "RESET":
        print("Cancelled. Nothing changed.")
        return 1
    try:
        res = reset(root)
    except Exception as e:
        print(f"Backup failed, nothing was deleted: {e}")
        return 1
    print(f"Removed {len(res['removed'])} paths ({res['files']} files):")
    print("\n".join("  " + p for p in res["removed"]) or "  (nothing)")
    if res["backup"]:
        print(f"Backup: {res['backup']}")
    if res["problems"]:
        print("Could not remove (close any program using them, then run again):")
        print("\n".join("  " + p for p in res["problems"]))
    print(f"Wrote data/{START_FILE} (start_date {res['start']['start_date']}).")
    print(f"Start the Live Desk: the History tab now starts from {res['start']['start_date']}.")
    return 0 if not res["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
