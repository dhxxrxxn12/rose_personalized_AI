"""Routines for Rose: named shortcuts made of plain-language steps.

Saving a routine stores its steps in routines.json. Running one hands the steps
back to Rose, who carries them out in order with her usual tools, so the normal
safety rules (like asking before sending a message) still apply.
"""
import json
import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "routines.json")

note = lambda msg: None  # app.py replaces this so actions show on the dashboard
_lock = threading.Lock()


def _read():
    try:
        with open(FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _write():
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE)


_data = _read()   # key -> {"name", "steps", "saved"}


def _key(name):
    return " ".join(name.lower().split())


def _find(name):
    k = _key(name)
    if k in _data:
        return [k]
    return [x for x in _data if len(x) >= 3 and (x in k or k in x)]


# ------------------------------------------- used by app.py
def names():
    return [v["name"] for v in _data.values()]


def items():
    return [{"name": v["name"], "steps": v["steps"]} for v in _data.values()]


# ------------------------------------------------------------------ tools
def save_routine(name: str, steps: list[str]) -> str:
    """Save (or update) a named routine: a shortcut made of steps Rose can run later. name is short, like 'work mode'. steps is a list of clear one-line instructions in order, such as 'Open GitHub and Gmail in tabs'. Only call this when the owner asks to save a routine. If they say to save what they just did, build the steps from this conversation."""
    clean = [s.strip()[:300] for s in steps if s and s.strip()][:15]
    if not name.strip() or not clean:
        return "I need a name and at least one step."
    with _lock:
        k = _key(name)
        if k not in _data and len(_data) >= 30:
            return "That's too many routines. Delete one first."
        updated = k in _data
        _data[k] = {"name": name.strip()[:40], "steps": clean, "saved": time.strftime("%Y-%m-%d")}
        _write()
    note(f"Saved routine: {name.strip()}")
    return f"{'Updated' if updated else 'Saved'} the '{name.strip()}' routine with {len(clean)} step(s)."


def run_routine(name: str) -> str:
    """Run a saved routine. Call this whenever the owner asks to run, start or apply a routine, or simply says the name of one. You then get its steps and must carry them out."""
    hits = _find(name)
    if not hits:
        return "No routine matches that. Saved routines: " + (", ".join(names()) or "none yet") + "."
    if len(hits) > 1:
        return "More than one routine matches: " + ", ".join(_data[h]["name"] for h in hits) + ". Ask which one."
    r = _data[hits[0]]
    note(f"Running routine: {r['name']}")
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(r["steps"], 1))
    return (f"Routine '{r['name']}'. Carry out these steps in order with your tools, without stopping to ask "
            f"between steps. Still get the owner's yes before sending any message or email.\n{steps}")


def list_routines(name: str = "") -> str:
    """List the saved routines. If a name is given, show that routine's steps."""
    if name.strip():
        hits = _find(name)
        if not hits:
            return "No routine matches that."
        return "\n".join(f"{_data[h]['name']}:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(_data[h]["steps"], 1))
                         for h in hits)
    return "\n".join(f"- {n}" for n in names()) or "No routines saved yet."


def delete_routine(name: str) -> str:
    """Delete a saved routine. Only call this when the owner asks."""
    hits = _find(name)
    if len(hits) != 1:
        return "I couldn't tell which routine you mean." if hits else "No routine matches that."
    with _lock:
        gone = _data.pop(hits[0])
        _write()
    note(f"Deleted routine: {gone['name']}")
    return f"Deleted '{gone['name']}'."


TOOLS = [save_routine, run_routine, list_routines, delete_routine]