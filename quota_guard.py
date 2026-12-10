"""Keeps Rose inside Gemini's daily free quota without making her dumber.

Where the quota goes, and what this file does about it:
  * Every model request counts. Rose used to spend several per message (the answer, a second call to
    build cards, extra rounds for tools). -> select_tools() sends only the tools a message needs,
    cards_worth_it() skips the card call for ordinary chat, AFC_MAX_CALLS caps tool loops.
  * Simple commands and repeat questions cost nothing -> router.fast_command() (no AI) and ReplyCache.
  * Gemini limits are per model and project, but Rose's GEMINI_DAILY_BUDGET is one total across the
    configured ladder. Guard counts calls, remembers models that hit upstream limits, and pick_model()
    walks down the ladder only when a model is unavailable.
  * When Gemini is truly used up, route() keeps instant commands working and says plainly when Gemini
    comes back (in your local time) instead of failing silently. The last slice of the day (GEMINI_RESERVE)
    is kept for important requests, so casual chat pauses first.

No dependencies beyond the standard library.
"""
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
HERE = os.path.dirname(os.path.abspath(__file__))

# ---- settings (all can go in .env) -------------------------------------------------
DAILY_BUDGET = int(os.getenv("GEMINI_DAILY_BUDGET", "200"))      # total requests across the model ladder per day
RESERVE = float(os.getenv("GEMINI_RESERVE", "0.15"))             # last 15% is kept for important requests
RPM = int(os.getenv("GEMINI_RPM", "8"))                          # requests per minute you allow yourself
MODEL_LADDER = [m.strip() for m in os.getenv(
    "GEMINI_MODEL_LADDER", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-2.5-flash-lite").split(",") if m.strip()]
AFC_MAX_CALLS = int(os.getenv("GEMINI_MAX_TOOL_ROUNDS", "6"))    # cap on tool-call rounds per message
HISTORY_TURNS = int(os.getenv("GEMINI_HISTORY_TURNS", "10"))     # fewer past turns = fewer tokens


def _pacific_day(ts=None):
    return datetime.fromtimestamp(ts or time.time(), PACIFIC).strftime("%Y-%m-%d")


def next_reset_local(ts=None):
    """When the daily quota resets (midnight Pacific), as a friendly local time like '1:30 PM'."""
    now = datetime.fromtimestamp(ts or time.time(), PACIFIC)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    local = nxt.astimezone()
    return local.strftime("%I:%M %p").lstrip("0") + (" tomorrow" if local.date() > datetime.now().astimezone().date() else " today")


# ---- the counter -------------------------------------------------------------------
class Guard:
    def __init__(self, path=None, clock=time.time):
        self.path = path or os.path.join(HERE, "quota.json")
        self.clock = clock
        self.lock = threading.Lock()
        self.recent = {}                     # model -> deque of call times (for the per-minute limit)
        self.cooldown = {}                   # model -> time until which we wait (per-minute 429)
        self.state = {"day": _pacific_day(clock()), "used": {}, "exhausted": {}, "missing": []}
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            if saved.get("day") == self.state["day"]:
                self.state = saved
        except Exception:
            pass

    # -- bookkeeping
    def _roll(self):
        d = _pacific_day(self.clock())
        if self.state["day"] != d:
            self.state = {"day": d, "used": {}, "exhausted": {}, "missing": self.state.get("missing", [])}

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def record(self, model, n=1):
        """Call once per request sent to Gemini (a tool round counts as its own request)."""
        with self.lock:
            self._roll()
            self.state["used"][model] = self.state["used"].get(model, 0) + n
            q = self.recent.setdefault(model, deque())
            q.extend([self.clock()] * n)
            self._save()

    def used(self, model=None):
        with self.lock:
            self._roll()
            u = self.state["used"]
            return u.get(model, 0) if model else sum(u.values())

    # -- is this model usable right now?
    def wait_seconds(self, model):
        """0 if a request can go now, else how long to wait (per-minute limit or a 429 cooldown)."""
        with self.lock:
            now = self.clock()
            wait = max(0.0, self.cooldown.get(model, 0) - now)
            q = self.recent.setdefault(model, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= RPM:
                wait = max(wait, 60 - (now - q[0]))
            return round(wait, 1)

    def usable(self, model, important=False):
        with self.lock:
            self._roll()
            if model in self.state["missing"] or self.state["exhausted"].get(model) == self.state["day"]:
                return False
            # This is Rose's overall daily cap. The ladder is for replacing a
            # model Gemini says is unavailable, not for multiplying the budget.
            used = sum(self.state["used"].values())
            limit = DAILY_BUDGET if important else int(DAILY_BUDGET * (1 - RESERVE))
            return used < limit

    def pick_model(self, important=False, ladder=None):
        """First model in the ladder that still has room today, or None."""
        for m in ladder or MODEL_LADDER:
            if self.usable(m, important):
                return m
        return None

    # -- errors from Gemini
    def handle_error(self, model, err):
        """Understands a Gemini error. Returns {"kind": "daily"|"minute"|"missing"|"other", "retry_after": sec}."""
        text = str(err)
        low = text.lower()
        m = (re.search(r"retry in\s+([\d.]+)\s*(?:s|seconds?)\b", text, re.I)
             or re.search(r"retrydelay['\"]?:\s*['\"]?([\d.]+)", text, re.I))
        retry = float(m.group(1)) if m else None
        with self.lock:
            self._roll()
            if "not_found" in low or ("404" in text and "model" in low) or "is not found" in low or "no longer available" in low:
                if model not in self.state["missing"]:
                    self.state["missing"].append(model)
                self._save()
                return {"kind": "missing", "retry_after": None}
            if "429" in text or "resource_exhausted" in low or "quota" in low:
                if "perday" in low.replace(" ", "").replace("_", "") or "per day" in low or "daily" in low:
                    self.state["exhausted"][model] = self.state["day"]
                    self._save()
                    return {"kind": "daily", "retry_after": None}
                self.cooldown[model] = self.clock() + (retry or 30) + 1
                return {"kind": "minute", "retry_after": retry or 30}
        return {"kind": "other", "retry_after": None}

    # -- numbers for the page
    def status(self):
        with self.lock:
            self._roll()
            used = sum(self.state["used"].values())
            model = next((m for m in MODEL_LADDER if m not in self.state["missing"]
                          and self.state["exhausted"].get(m) != self.state["day"]
                          and used < DAILY_BUDGET), None)
            return {"model": model, "used": used, "budget": DAILY_BUDGET,
                    "total_used": used,
                    "pct": round(100 * used / DAILY_BUDGET) if DAILY_BUDGET else 0,
                    "all_used_up": model is None, "resets": next_reset_local(self.clock())}


# ---- repeat questions cost nothing --------------------------------------------------
_TIMELY = re.compile(r"\b(today|now|latest|news|weather|time|date|tonight|tomorrow|current|currently|this (?:week|month)|"
                     r"inbox|calendar|reminder|my |me |i |remember|price|score)\b", re.I)


def _norm(t):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", t.lower())).strip()


class ReplyCache:
    """Remembers answers to general questions for a while. Anything personal or time-sensitive is never cached."""

    def __init__(self, ttl=6 * 3600, size=200):
        self.ttl, self.size, self.data = ttl, size, {}

    def cacheable(self, text):
        return 2 <= len(text.split()) <= 25 and not _TIMELY.search(text)

    def get(self, text):
        if not self.cacheable(text):
            return None
        hit = self.data.get(_norm(text))
        return hit[1] if hit and time.time() - hit[0] < self.ttl else None

    def put(self, text, reply):
        if self.cacheable(text) and reply:
            if len(self.data) >= self.size:
                self.data.pop(next(iter(self.data)))
            self.data[_norm(text)] = (time.time(), reply)


# ---- send only what a message needs --------------------------------------------------
TOOL_GROUPS = {
    "memory": {"remember", "forget", "recall_all", "recall_conversation"},
    "google": {"check_email", "read_email", "draft_reply", "draft_email", "list_events", "create_event"},
    "media": {"music_control", "play_music", "now_playing", "set_volume", "adjust_volume", "mute_sound",
              "take_note", "open_tabs", "play_youtube", "instagram_message", "press_send", "open_app",
              "open_url", "search", "fetch_url", "find_files", "list_apps"},
    "reminders": {"current_time", "set_timer", "set_reminder", "list_reminders", "cancel_reminder"},
    "routines": {"save_routine", "run_routine", "list_routines", "delete_routine"},
    "briefing": {"morning_briefing", "current_time", "list_events", "check_email"},
    "webdev": {"generate_website", "revise_website", "generate_component_library",
               "generate_design_system", "create_sitemap", "generate_ui_pattern",
               "list_websites", "delete_website"},
    "ads": {"create_product_ad", "revise_product_ad", "list_product_ads",
            "delete_product_ad"},
}
_GROUP_WORDS = {
    "google": r"e-?mails?|inbox|calendar|meetings?|events?|schedule|draft|appointments?",
    "media": r"play|music|song|volume|open|youtube|note|instagram|dm|message|file|search|browser|tab|spotify|launch",
    "reminders": r"remind|timer|alarm|reminder|what time|the time",
    "routines": r"routine|mode|shortcut",
    "briefing": r"good morning|briefing|brief me|my day|summary of my day",
    "webdev": r"website|web ?site|webpage|web ?page|landing page|portfolio|storefront|"
              r"web ?app|component|design system|sitemap|site map|ui pattern|web studio|"
              r"redesign|front[- ]?end",
    "ads": r"ads?|adverts?|advertis(?:e|ing|ement|ements)|commercials?|promos?|"
           r"promotions?|product (?:video|ad|commercial)|campaign|reels?|tiktoks?|ad studio",
}
_ANY_ACTION = re.compile(r"\b(remind|schedule|calendar|meeting|event|email|mail|inbox|draft|send|text|message|dm|instagram|"
                         r"call|book|add|create|delete|cancel|save|routine|play|open|set|turn|briefing|good morning|note|"
                         r"alarm|timer|volume|find|search|remember|forget|task|follow|research|build|design)\b", re.I)


def select_tools(all_tools, text):
    """Returns the subset of tool functions this message could need.

    search and current_time stay in every request: the system prompt tells Rose
    to use them for dates and current facts, so removing them makes the model
    call a tool that does not exist.
    """
    names = {"remember", "forget", "recall_all", "recall_conversation", "search", "current_time"}
    matched = False
    for g, words in _GROUP_WORDS.items():
        if re.search(rf"\b(?:{words})\b", text, re.I):
            names |= TOOL_GROUPS[g]
            matched = True
    if not matched and _ANY_ACTION.search(text):
        return list(all_tools)               # an action we can't place: give everything
    return [t for t in all_tools if getattr(t, "__name__", "") in names]


def cards_worth_it(user_text, reply):
    """Is the extra 'build cards' request worth a quota unit? Not for ordinary chat."""
    if re.search(r"\b(show me|chart|graph|visual|compare|breakdown|statistics|stats|dashboard)\b", user_text, re.I):
        return True
    return len(re.findall(r"\d[\d,.]*", reply)) >= 3 and len(reply) > 160


# ---- the final decision -------------------------------------------------------------
def route(decision, guard, text=""):
    """Combines router.decide() with what quota is left.

    Returns {"provider": "gemini"|"none", "model", "reason", "message"}.
    'none' means Gemini can't be used for this message right now, and message says why in plain words.
    Instant commands never get here: router.fast_command() answers them first, with no quota.
    """
    important = bool(decision.get("important") or decision.get("tools"))
    model = guard.pick_model(important=important)
    if model:
        return {"provider": "gemini", "model": model, "reason": decision.get("reason", ""), "message": ""}
    st = guard.status()
    if not important and guard.pick_model(important=True):
        return {"provider": "none", "model": None, "reason": "saving quota for important requests",
                "message": f"I'm saving the last bit of today's Gemini allowance for research, email and reminders, "
                           f"so casual chat is paused until {st['resets']}. Quick commands like volume, music and "
                           f"timers still work."}
    return {"provider": "none", "model": None, "reason": "Gemini quota used up",
            "message": f"I've used up today's Gemini allowance, so I can't answer that right now. It comes back at "
                       f"{st['resets']}. Quick commands like volume, music and timers still work."}
