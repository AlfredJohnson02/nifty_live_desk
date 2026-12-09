"""Collapsible blocks for the two trigger tabs and the Trades & Claude tab (display only).

Each block's open/closed state lives in st.session_state under a stable key (e.g. "hist_open_trades"). These are
plain keys, not widget keys, so Streamlit keeps them through auto-refreshes, reruns and tab switches. They're also
mirrored to data/ui_prefs.json so they survive app restarts. The header is a full-width button styled as a
sub-heading (CSS in history_view.CSS, selector [class*="st-key-hxc_"]): click to minimise / expand.
"""
import paths as P
import json
import os

import streamlit as st

PREFS_PATH = P.data("ui_prefs.json")
PREFIXES = ("hist_open_", "trig_open_", "strat_open_")       # strat_open_: the Trades & Claude tab


def _load():
    if st.session_state.get("_ui_prefs_loaded"):
        return
    st.session_state["_ui_prefs_loaded"] = True
    try:
        with open(PREFS_PATH, encoding="utf-8") as f:
            for k, v in (json.load(f) or {}).items():
                if k.startswith(PREFIXES) and isinstance(v, bool):
                    st.session_state.setdefault(k, v)
    except (OSError, ValueError, AttributeError):
        pass


def _save():
    prefs = {k: bool(v) for k, v in st.session_state.items() if isinstance(k, str) and k.startswith(PREFIXES)}
    try:
        os.makedirs(os.path.dirname(PREFS_PATH), exist_ok=True)
        tmp = PREFS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=1, sort_keys=True)
        os.replace(tmp, PREFS_PATH)
    except OSError:
        pass                                  # remembering the layout must never break the page


def is_open(key):
    _load()
    return bool(st.session_state.get(key, True))       # default: expanded


def _flip(key):
    st.session_state[key] = not is_open(key)
    _save()


def set_all(keys, value):
    _load()
    for k in keys:
        st.session_state[k] = value
    _save()


def _md(text):
    """Plain text for a button label (Markdown): no brackets / emphasis surprises."""
    return str(text).replace("[", "(").replace("]", ")").replace("*", "·").replace("_", " ")


def _button(*a, **kw):
    try:
        return st.button(*a, width="stretch", **kw)
    except TypeError:
        return st.button(*a, use_container_width=True, **kw)


def header(key, title, hint=""):
    """A clickable block header (▾ open / ▸ minimised) with a grey one-line hint on the right. Returns True if
    the block is open (draw its content), False if minimised."""
    op = is_open(key)
    label = f"{'▾' if op else '▸'} {_md(title)}" + (f" :gray[{_md(hint)}]" if hint else "")
    _button(label, key=f"hxc_{key}", on_click=_flip, args=(key,), type="tertiary")
    return op


def controls(keys, gid, whole_tab=False):
    """'Collapse all' / 'Expand all' for a group of blocks ('... everything' for the whole tab)."""
    what = "everything" if whole_tab else "all"
    c1, c2 = st.columns(2, gap="small")
    with c1:
        _button(f"Collapse {what}", key=f"hxall_{gid}_off", on_click=set_all, args=(list(keys), False),
                type="tertiary")
    with c2:
        _button(f"Expand {what}", key=f"hxall_{gid}_on", on_click=set_all, args=(list(keys), True), type="tertiary")


def heading(title, note, keys, gid):
    """A big main heading (not collapsible) with Collapse all / Expand all for its blocks on the right."""
    left, right = st.columns([8, 1.8], vertical_alignment="bottom")
    with left:
        st.markdown(f"<div class='hx-sec'>{title}</div>" + (f"<div class='hx-note'>{note}</div>" if note else ""),
                    unsafe_allow_html=True)
    with right:
        controls(keys, gid)


def note(text):
    if text:
        st.markdown(f"<div class='hx-note' style='margin:-4px 0 8px 30px'>{text}</div>", unsafe_allow_html=True)
