"""Rose's unified daily agenda.

Combines the three things the owner actually plans around:

- calendar events (Google Calendar, when connected)
- pending reminders and timers
- open tracked tasks

`whats_on_today()` is exposed to the model as a tool; `build_agenda()` backs the
`/agenda` endpoint and the HUD "Today" card. Everything is read-only.
"""
import time
from datetime import datetime

note = lambda msg: None


def _calendar_events(days=1):
    try:
        import google_tools
        events = google_tools.event_items(days)
    except Exception:
        return []
    return [
        {"when": str(event.get("when", "")), "title": str(event.get("title", ""))}
        for event in events if isinstance(event, dict)
    ]


def _upcoming_reminders(now=None):
    try:
        import reminder_tools
        rows = reminder_tools.pending()
    except Exception:
        return []
    now = time.time() if now is None else now
    out = []
    for row in rows:
        due = row.get("due")
        if not isinstance(due, (int, float)):
            continue
        out.append({
            "title": str(row.get("message", "")),
            "when": str(row.get("when", "")),
            "due": float(due),
            "in_seconds": max(0, int(due - now)),
            "overdue": due <= now,
        })
    out.sort(key=lambda item: item["due"])
    return out


def _open_tasks(limit=20):
    try:
        import task_tools
        rows = task_tools.open_items(limit=limit)
    except Exception:
        return []
    return [
        {"title": str(task.get("title", "")), "due": str(task.get("due", ""))}
        for task in rows if isinstance(task, dict)
    ]


def _human_gap(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"in {seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"in {minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"in {hours}h {minutes}m" if minutes else f"in {hours}h"
    days, hours = divmod(hours, 24)
    return f"in {days}d {hours}h" if hours else f"in {days}d"


def _summary(events, reminders, tasks, next_item):
    lines = []
    if next_item:
        when = f" ({next_item['when']})" if next_item.get("when") else ""
        lines.append(f"Next: {next_item['title']}{when}.")
    if events:
        lines.append("Calendar: " + "; ".join(
            f"{event['when']} — {event['title']}" for event in events[:5]) + ".")
    if reminders:
        lines.append("Reminders: " + "; ".join(
            f"{reminder['when']} — {reminder['title']} ({_human_gap(reminder['in_seconds'])})"
            for reminder in reminders[:5]) + ".")
    if tasks:
        lines.append("Open tasks: " + "; ".join(
            task["title"] + (f" (due {task['due']})" if task["due"] else "")
            for task in tasks[:5]) + ".")
    return " ".join(lines) or "Nothing scheduled. A clear day."


def build_agenda(now=None):
    """Return a structured, read-only agenda for today."""
    now_ts = time.time() if now is None else float(now)
    moment = datetime.fromtimestamp(now_ts).astimezone()
    events = _calendar_events(1)
    reminders = _upcoming_reminders(now_ts)
    tasks = _open_tasks()

    next_item = None
    if reminders:
        first = reminders[0]
        next_item = {"kind": "reminder", "title": first["title"],
                     "when": first["when"], "in_seconds": first["in_seconds"]}
    elif events:
        next_item = {"kind": "event", "title": events[0]["title"],
                     "when": events[0]["when"]}
    elif tasks:
        next_item = {"kind": "task", "title": tasks[0]["title"],
                     "when": tasks[0]["due"]}

    return {
        "generated": moment.isoformat(timespec="minutes"),
        "date": moment.strftime("%A %d %B"),
        "events": events,
        "reminders": reminders,
        "tasks": tasks,
        "next": next_item,
        "counts": {"events": len(events), "reminders": len(reminders),
                   "tasks": len(tasks)},
        "summary": _summary(events, reminders, tasks, next_item),
    }


def whats_on_today() -> str:
    """Show the owner's unified agenda for today: calendar events, pending reminders and open tasks, with the next item. Use whenever they ask what is on today, what is next, or to plan the day."""
    agenda = build_agenda()
    note("Built today's agenda")
    lines = [agenda["date"]]
    next_item = agenda["next"]
    if next_item:
        when = f" — {next_item['when']}" if next_item.get("when") else ""
        lines.append(f"Next up: {next_item['title']}{when}")
    if agenda["events"]:
        lines.append("Calendar:\n" + "\n".join(
            f"- {event['when']}: {event['title']}" for event in agenda["events"]))
    if agenda["reminders"]:
        lines.append("Reminders:\n" + "\n".join(
            f"- {reminder['when']}: {reminder['title']} "
            f"({_human_gap(reminder['in_seconds'])})"
            for reminder in agenda["reminders"]))
    if agenda["tasks"]:
        lines.append("Open tasks:\n" + "\n".join(
            f"- {task['title']}" + (f" (due {task['due']})" if task["due"] else "")
            for task in agenda["tasks"]))
    if len(lines) == 1:
        lines.append("Nothing scheduled. A clear day.")
    return "\n".join(lines)


TOOLS = [whats_on_today]
