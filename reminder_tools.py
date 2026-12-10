"""Reminders and timers for Rose.

Reminders are saved in reminders.json, so they survive restarts. A background
thread checks them every couple of seconds. On macOS, a due reminder shows a
local notification; in headless mode, it relies on the Telegram owner push.
"""
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "reminders.json")
ALERT_STATE = os.path.join(HERE, "alert_delivery_state.json")

note = lambda msg: None  # app.py replaces this so actions show on the dashboard
push = lambda _text: None
_lock = threading.RLock()
_items = []    # {"id", "message", "due" (epoch seconds), "fired"}
_alerts = []   # persisted outbox waiting for the page
_alert_ids = {}  # alert id -> first queued timestamp, retained after delivery
_alert_state_loaded = False
_started = False


def _save():
    cutoff = time.time() - 86400
    _items[:] = [i for i in _items if not (i["fired"] and i["due"] < cutoff)]
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE)


def _fmt(ts):
    return datetime.fromtimestamp(ts).strftime("%a %d %b, %I:%M %p")


def _load_alert_state_locked():
    global _alert_state_loaded
    if _alert_state_loaded:
        return
    try:
        with open(ALERT_STATE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            saved_ids = data.get("ids", {})
            if isinstance(saved_ids, dict):
                _alert_ids.update({str(k): float(v) for k, v in saved_ids.items()})
            pending = data.get("pending", [])
            if isinstance(pending, list):
                known = set()
                for alert in pending:
                    if isinstance(alert, dict) and alert.get("id") and alert["id"] not in known:
                        _alerts.append(alert)
                        known.add(alert["id"])
    except (OSError, ValueError, TypeError):
        pass
    _alert_state_loaded = True


def _save_alert_state_locked():
    cutoff = time.time() - 30 * 86400
    for alert_id, queued_at in list(_alert_ids.items()):
        if queued_at < cutoff:
            del _alert_ids[alert_id]
    tmp = ALERT_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ids": _alert_ids, "pending": _alerts}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ALERT_STATE)


def _notify(msg, title="Rose"):
    if os.getenv("ROSE_HEADLESS", "").strip() == "1" or sys.platform != "darwin":
        return
    script = ('on run argv\ndisplay notification (item 1 of argv) '
              'with title (item 2 of argv) sound name "Glass"\nend run')
    try:
        subprocess.run(["osascript", "-e", script, msg, title], capture_output=True, timeout=10)
    except Exception:
        pass


def _spoken(item):
    m = item["message"]
    return m if m.lower().startswith("your ") else "Reminder: " + m


def _push_owner(text):
    threading.Thread(target=push, args=(text,), daemon=True).start()


def _fire(item, late):
    item["fired"] = True
    text = _spoken(item).rstrip()
    if late:
        text += ("" if text[-1] in ".!?" else ".") + " This was due earlier."
    queued = notify_now(item["message"], spoken=text, title="Reminder",
                        alert_id=f"reminder:{item.get('id') or uuid.uuid4().hex}")
    if queued:
        _push_owner(text)


def notify_now(message: str, spoken: str = "", title: str = "Rose", alert_id: str = ""):
    """Queue one persisted alert by id and show its macOS notification once."""
    message = message.strip()[:240]
    if not message:
        return False
    alert_id = alert_id.strip() or uuid.uuid4().hex
    queued = False
    with _lock:
        _load_alert_state_locked()
        if alert_id in _alert_ids:
            return False
        now = time.time()
        _alert_ids[alert_id] = now
        _alerts.append({"id": alert_id, "title": title[:40],
                        "text": (spoken.strip() or message)[:300],
                        "message": message, "at": now})
        _save_alert_state_locked()
        queued = True
    if queued:
        threading.Thread(target=_notify, args=(message, title), daemon=True).start()
    return queued


def _loop():
    while True:
        now = time.time()
        with _lock:
            changed = False
            for it in _items:
                if not it["fired"] and it["due"] <= now:
                    _fire(it, late=now - it["due"] > 120)
                    changed = True
            if changed:
                _save()
        time.sleep(2)


def start():
    """Load saved reminders and start the background checker (call once)."""
    global _started
    if _started:
        return
    _started = True
    try:
        with open(FILE, encoding="utf-8") as f:
            _items[:] = json.load(f)
    except Exception:
        _items[:] = []
    with _lock:
        _load_alert_state_locked()
    threading.Thread(target=_loop, daemon=True).start()


# ------------------------------------------------ used by app.py endpoints
def pop_alerts():
    """Return each queued alert once; delivery is persisted before it is returned."""
    with _lock:
        _load_alert_state_locked()
        fresh = list(_alerts)
        if fresh:
            _alerts.clear()
            _save_alert_state_locked()
        return fresh


def pending():
    with _lock:
        return [{"message": i["message"], "when": _fmt(i["due"]), "due": i["due"]}
                for i in sorted(_items, key=lambda x: x["due"]) if not i["fired"]]


def pending_count():
    with _lock:
        return sum(1 for i in _items if not i["fired"])


# ------------------------------------------------------------------ tools
def _add(message, due):
    with _lock:
        if sum(1 for i in _items if not i["fired"]) >= 50:
            return False
        _items.append({"id": uuid.uuid4().hex[:8], "message": message.strip()[:200],
                       "due": due, "fired": False})
        _save()
    return True


def current_time() -> str:
    """Get the owner's current local date and time. Call this whenever you need to know today's date or the time, for example to work out 'tomorrow at 7'."""
    return datetime.now().astimezone().strftime("%A %d %B %Y, %I:%M %p (%Z)")


def set_timer(minutes: float, label: str = "") -> str:
    """Start a countdown timer. minutes can be a fraction (0.5 is 30 seconds). label is what the timer is for, like 'pasta'."""
    if minutes <= 0 or minutes > 24 * 60:
        return "A timer must be between a few seconds and 24 hours."
    due = time.time() + minutes * 60
    msg = f"Your {label.strip()} timer is up." if label.strip() else "Your timer is up."
    if not _add(msg, due):
        return "There are too many pending reminders already."
    note(f"Timer set: {label or 'timer'} ({minutes:g} min)")
    return f"Timer set. It will go off at {datetime.fromtimestamp(due).strftime('%I:%M:%S %p')}."


def set_reminder(message: str, in_minutes: float = 0, at: str = "") -> str:
    """Remind the owner of something. Give EITHER in_minutes (for 'in 20 minutes', 'in 2 hours' = 120) OR at, a local date-time like 2026-12-06T17:30:00 (for 'at 5:30 pm' or 'tomorrow at 7'). Call current_time first if you need to work out the date."""
    if not message.strip():
        return "What should I remind you about?"
    if at:
        try:
            d = datetime.fromisoformat(at)
        except ValueError:
            return "I couldn't read that time."
        due = (d if d.tzinfo else d.astimezone()).timestamp()
    elif in_minutes > 0:
        due = time.time() + in_minutes * 60
    else:
        return "Tell me when: in how many minutes, or at what time."
    if due <= time.time():
        return "That time has already passed."
    if due > time.time() + 90 * 86400:
        return "I only schedule reminders up to 90 days ahead."
    if not _add(message, due):
        return "There are too many pending reminders already."
    note(f"Reminder set for {_fmt(due)}: {message}")
    return f"Okay. I'll remind you on {_fmt(due)}."


def list_reminders() -> str:
    """List all pending reminders and timers with the time each will go off."""
    items = pending()
    note("Checked reminders")
    return "\n".join(f"- {i['when']}: {i['message']}" for i in items) or "Nothing is scheduled."


def cancel_reminder(keyword: str) -> str:
    """Cancel pending reminders or timers whose text contains the keyword. Use the keyword 'all' to cancel everything."""
    kw = keyword.strip().lower()
    with _lock:
        hit = [i for i in _items if not i["fired"] and (kw == "all" or kw in i["message"].lower())]
        for i in hit:
            _items.remove(i)
        _save()
    note(f"Cancelled {len(hit)} reminder(s)")
    return f"Cancelled {len(hit)}." if hit else "I didn't find a matching reminder."


TOOLS = [current_time, set_timer, set_reminder, list_reminders, cancel_reminder]
