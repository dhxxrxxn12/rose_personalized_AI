"""Persistent task tracking and low-noise follow-ups for Rose."""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "tasks.json")

note = lambda msg: None
_lock = threading.Lock()
_items = []
_started = False
_MAX_OPEN = 100
_MAX_NUDGES = 3
_FOLLOWUP_SECONDS = 24 * 60 * 60

try:
    import reminder_tools as rt
except ImportError:
    rt = None


def _save():
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE)


def _parse_local(value):
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.astimezone()


def _format(ts):
    return datetime.fromtimestamp(ts).astimezone().strftime("%a %d %b, %I:%M %p")


def _find(keyword):
    q = " ".join(keyword.lower().split())
    if not q:
        return []
    matches = [t for t in _items if not t["done"] and q in t["title"].lower()]
    if matches:
        return matches
    words = set(q.split())
    return [t for t in _items if not t["done"] and words & set(t["title"].lower().split())]


def open_items(limit=20):
    """Return open tasks in due-date order for briefings and the dashboard."""
    with _lock:
        rows = [dict(t) for t in _items if not t["done"]]
    rows.sort(key=lambda t: (t["due"] or t["next_followup"] or float("inf"), t["created"]))
    return [{"id": t["id"], "title": t["title"],
             "due": _format(t["due"]) if t["due"] else "",
             "next_followup": _format(t["next_followup"]) if t["next_followup"] else "",
             "followups_sent": t["followups_sent"]} for t in rows[:max(1, min(int(limit), 100))]]


def pending_count():
    with _lock:
        return sum(not t["done"] for t in _items)


def add_task(title: str, due_at: str = "", follow_up_at: str = "") -> str:
    """Track an unfinished task. Dates use local ISO format, e.g. 2026-12-08T09:00:00. Without a follow-up time, Rose checks in the next day (or on the due date if sooner)."""
    title = " ".join(title.strip().split())
    if not title:
        return "Tell me what task to track."
    if len(title) > 180:
        title = title[:180]

    now = time.time()
    try:
        due = _parse_local(due_at).timestamp() if due_at.strip() else None
        followup = _parse_local(follow_up_at).timestamp() if follow_up_at.strip() else None
    except ValueError:
        return "I couldn't read that date. Use a local ISO date and time like 2026-12-08T09:00:00."
    if due is not None and due <= now:
        return "That due time has passed. Give me a future date and time."
    if followup is not None and followup <= now:
        return "That follow-up time has passed. Give me a future date and time."
    if followup is None:
        followup = due if due is not None else now + _FOLLOWUP_SECONDS

    with _lock:
        if sum(not t["done"] for t in _items) >= _MAX_OPEN:
            return "There are too many open tasks. Complete one before adding another."
        task = {"id": uuid.uuid4().hex[:8], "title": title, "created": now,
                "due": due, "next_followup": followup, "followups_sent": 0,
                "done": False, "completed": None}
        _items.append(task)
        _save()
    note(f"Tracking task: {title}")
    return f"Added '{title}' to your tasks. I'll check in on {_format(followup)} unless you finish it first."


def list_tasks() -> str:
    """List unfinished tasks and their due times."""
    items = open_items()
    note("Checked open tasks")
    if not items:
        return "You have no open tracked tasks."
    return "\n".join("- " + x["title"] + (f" (due {x['due']})" if x["due"] else "") for x in items)


def complete_task(keyword: str) -> str:
    """Mark a matching tracked task complete when the owner says it is done."""
    with _lock:
        hits = _find(keyword)
        if len(hits) != 1:
            return ("Which task did you finish? " + "; ".join(t["title"] for t in hits)) if hits else "I couldn't find an open task matching that."
        task = hits[0]
        task["done"] = True
        task["completed"] = time.time()
        _save()
    note(f"Completed task: {task['title']}")
    return f"Marked '{task['title']}' complete. I'll stop following up on it."


def snooze_task(keyword: str, in_minutes: float = 60) -> str:
    """Delay the next check-in for a matching open task."""
    if in_minutes < 1 or in_minutes > 30 * 24 * 60:
        return "Snooze time must be between 1 minute and 30 days."
    with _lock:
        hits = _find(keyword)
        if len(hits) != 1:
            return ("Which task should I snooze? " + "; ".join(t["title"] for t in hits)) if hits else "I couldn't find an open task matching that."
        task = hits[0]
        task["next_followup"] = time.time() + in_minutes * 60
        task["followups_sent"] = 0
        _save()
    note(f"Snoozed task follow-up: {task['title']}")
    return f"Okay, I'll check in about '{task['title']}' on {_format(task['next_followup'])}."


def _followup_loop():
    while True:
        now = time.time()
        due = []
        with _lock:
            for task in _items:
                if task["done"] or not task["next_followup"] or task["next_followup"] > now:
                    continue
                if task["followups_sent"] >= _MAX_NUDGES:
                    task["next_followup"] = None
                    continue
                due_at = task["next_followup"]
                task["followups_sent"] += 1
                task["next_followup"] = now + _FOLLOWUP_SECONDS if task["followups_sent"] < _MAX_NUDGES else None
                due.append((task["id"], task["title"], task["followups_sent"], int(due_at)))
            if due:
                _save()
        if rt:
            for task_id, title, followup_no, due_at in due:
                rt.notify_now(f"How is '{title}' going?",
                              spoken=f"Quick check-in: how is {title} going?",
                              title="Task follow-up",
                              alert_id=f"task:{task_id}:followup:{followup_no}:{due_at}")
        time.sleep(30)


def start():
    """Load persisted tasks and start the background follow-up checker once."""
    global _started
    if _started:
        return
    _started = True
    try:
        with open(FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            _items[:] = [t for t in raw if isinstance(t, dict) and "id" in t and "title" in t]
    except (OSError, ValueError):
        _items.clear()
    threading.Thread(target=_followup_loop, daemon=True, name="rose-task-followups").start()


TOOLS = [add_task, list_tasks, complete_task, snooze_task]
