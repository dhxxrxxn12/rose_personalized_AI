"""Background calendar alerts for Rose."""
import json
import math
import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "proactive_state.json")
_started = False
_last_error = None
_state_lock = threading.Lock()
_notified = {}

try:
    if not os.path.isfile(os.path.join(HERE, "token.json")):
        raise ImportError("Google credentials are not configured.")
    import google_tools as gt
except ImportError:
    gt = None
try:
    import reminder_tools as rt
except ImportError:
    rt = None


def _settings():
    try:
        lead = int(os.getenv("CALENDAR_ALERT_MINUTES", "15"))
    except ValueError:
        lead = 15
    try:
        interval = int(os.getenv("CALENDAR_POLL_SECONDS", "120"))
    except ValueError:
        interval = 120
    return max(0, min(lead, 120)), max(30, min(interval, 600))


def _save():
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"notified": _notified}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def _check_events():
    lead, _ = _settings()
    if not lead or not gt or not rt:
        return
    now = time.time()
    events = gt.upcoming_events(hours=24)
    changed = False
    with _state_lock:
        for key, fired in list(_notified.items()):
            if fired < now - 7 * 86400:
                del _notified[key]
                changed = True
        for event in events:
            start = event["start"]
            if start <= now or start - now > lead * 60:
                continue
            key = f"{event['id']}:{int(start)}" if event.get("id") else f"{event['title']}:{int(start)}"
            alert_id = f"calendar:{key}"
            if key in _notified:
                continue
            minutes = max(1, math.ceil((start - now) / 60))
            title = event["title"][:160]
            message = f"Starts in about {minutes} minute{'s' if minutes != 1 else ''}: {title}"
            rt.notify_now(message, spoken=f"Calendar heads-up. {message}",
                          title="Calendar heads-up", alert_id=alert_id)
            _notified[key] = now
            changed = True
        if changed:
            _save()


def _loop():
    global _last_error
    while True:
        try:
            _check_events()
            _last_error = None
        except Exception as e:
            error = (type(e).__name__, str(e))
            if error != _last_error and error[0] != "NotConnected":
                print(f"[calendar alerts] {error[0]}: {error[1]}")
            _last_error = error
        _, interval = _settings()
        time.sleep(interval)


def start():
    """Load alert history and start the calendar watcher once."""
    global _started
    if _started:
        return
    _started = True
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("notified"), dict):
            _notified.update({str(k): float(v) for k, v in data["notified"].items()})
    except (OSError, ValueError, TypeError):
        _notified.clear()
    threading.Thread(target=_loop, daemon=True, name="rose-calendar-alerts").start()
