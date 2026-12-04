"""Absolute paths for every file the Live Desk reads or writes, based on the project folder (this file's folder),
so the app, the collector and reset_history.py use the same files whatever the working directory (run_live_desk.bat,
"streamlit run app.py" from PyCharm, tests...). Also: the history start date and the desk lock. Standard library only.
"""
import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA_DIR = str(DATA)
BACKUPS = ROOT / "backups"
START_FILE_NAME = "history_start.json"
LOCK_FILE_NAME = "desk.lock"


def data(*parts) -> str:
    """Absolute path of a file / folder inside data/."""
    return str(DATA.joinpath(*parts))


def root(*parts) -> str:
    """Absolute path of a file / folder in the project folder."""
    return str(ROOT.joinpath(*parts))


# ------------------------------------------------------------------------------------------------ history start
def start_info(data_dir=None) -> Optional[dict]:
    """data/history_start.json written by reset_history.py ({"start_date", "reset_at", "backup"}), or None."""
    try:
        with open(os.path.join(str(data_dir or DATA), START_FILE_NAME), encoding="utf-8") as f:
            d = json.load(f)
        date.fromisoformat(d["start_date"])
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def start_date(data_dir=None) -> Optional[str]:
    """History start date "YYYY-MM-DD" (India date), or None if the history was never reset."""
    d = start_info(data_dir)
    return d["start_date"] if d else None


def before_start(day, data_dir=None) -> bool:
    """True if `day` (date, datetime or "YYYY-MM-DD...") is before the history start date: never save it."""
    s = start_date(data_dir)
    if not s or day is None:
        return False
    if isinstance(day, datetime):
        day = day.date()
    return str(day)[:10] < s


# ------------------------------------------------------------------------------------------------ desk lock
def lock_path(data_dir=None) -> str:
    return os.path.join(str(data_dir or DATA), LOCK_FILE_NAME)


def pid_alive(pid) -> bool:
    """Is a process with this id running? (Windows: OpenProcess; elsewhere: signal 0.) Never kills anything."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259            # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_lock(data_dir=None, what="collector"):
    try:
        os.makedirs(str(data_dir or DATA), exist_ok=True)
        with open(lock_path(data_dir), "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "what": what, "since": datetime.now().isoformat(timespec="seconds")}, f)
    except OSError:
        pass


def remove_lock(data_dir=None):
    try:
        with open(lock_path(data_dir), encoding="utf-8") as f:
            if json.load(f).get("pid") != os.getpid():
                return                                       # another process's lock: leave it
    except (OSError, ValueError):
        return
    try:
        os.remove(lock_path(data_dir))
    except OSError:
        pass


def lock_holder(data_dir=None) -> Optional[int]:
    """The pid of a running collector holding data/desk.lock, or None (no lock, or a stale one)."""
    try:
        with open(lock_path(data_dir), encoding="utf-8") as f:
            pid = json.load(f).get("pid")
    except (OSError, ValueError, AttributeError):
        return None
    return pid if pid_alive(pid) else None
