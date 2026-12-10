"""Long-term memory for Rose.

Rose keeps two kinds of memory:

  * facts  - durable things about the owner (people, preferences, routines,
             projects, constraints). Stored in memory.json as a list of dicts.
  * history - the conversation itself (history.json, managed by app.py).
             This module only searches it.

The design goals, in order:

  1. Stay quiet. Most turns teach Rose nothing, so should_learn() is a cheap
     gate and the model only runs when a message actually sounds personal.
  2. Never duplicate. add() merges near-identical facts and lets a newer
     statement replace an older one instead of piling up contradictions.
  3. Stay small. prompt_block() sends only the facts that matter for the
     current message (plus pinned and recent ones) instead of dumping the
     whole list into every request.
  4. Keep private facts off the fallback. Facts marked sensitive are left out
     of prompts built with include_sensitive=False, which is what Rose uses
     for Groq while GROQ_ALLOW_SENSITIVE is off.
  5. Refuse secrets. Passwords, keys, card and ID numbers are rejected before
     they reach the file, whether they were typed by the owner or proposed by
     the model.

No third-party dependencies; standard library only.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import uuid
from datetime import date, datetime

CATEGORIES = {
    "person", "preference", "routine", "work", "health",
    "finance", "place", "goal", "general",
}

DEFAULT_PROMPT_LIMIT = int(os.getenv("ROSE_MEMORY_FACTS", "40"))
MAX_FACTS = int(os.getenv("ROSE_MEMORY_MAX", "500"))
# Cap the extra model requests memory may spend in a day. Chat no longer uses
# Gemini, so this leaves the everyday allowance intact.
CAPTURE_LIMIT = int(os.getenv("ROSE_MEMORY_CAPTURES", "40"))

# Anything that looks like a credential or an identifier is refused outright.
_SECRET = re.compile(
    r"\b(password|passcode|passphrase|pass\s?phrase|api[\s_-]?key|secret|"
    r"access\s?token|auth\s?token|private\s?key|seed\s?phrase|recovery\s?code|"
    r"ssn|social\s+security|passport\s+number|driver'?s?\s+licen[cs]e\s+number|"
    r"card\s+number|cvv|cvc|iban|routing\s+number|account\s+number|"
    r"pin\s+(?:code|number))\b", re.I)
_LONG_NUMBER = re.compile(r"\b(?:\d[ -]?){12,19}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

# "Sensitive" is a privacy flag, not a value judgement. These categories and
# words stay off providers that the owner has not explicitly trusted with
# personal data.
_SENSITIVE_CATEGORIES = {"health", "finance"}
_SENSITIVE_WORDS = re.compile(
    r"\b(medication|diagnos\w*|therapy|therapist|depress\w*|anxiety|illness|"
    r"surgery|pregnan\w*|salary|income|debt|mortgage|loan|bank|invest\w*|"
    r"insurance|divorce|argument|fight|diagnosis)\b", re.I)

# Tokens too common to say anything about what a message is about.
_STOP = {
    "a", "about", "after", "again", "all", "also", "am", "an", "and", "any",
    "are", "as", "at", "be", "because", "been", "before", "being", "but", "by",
    "can", "could", "did", "do", "does", "doing", "done", "for", "from", "get",
    "got", "had", "has", "have", "he", "her", "here", "him", "his", "how", "i",
    "if", "in", "into", "is", "it", "its", "just", "like", "me", "more", "most",
    "my", "of", "on", "one", "only", "or", "other", "our", "out", "over", "own",
    "said", "same", "she", "should", "so", "some", "still", "such", "than",
    "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "those", "to", "too", "up", "us", "very", "was", "we", "were", "what",
    "when", "where", "which", "while", "who", "why", "will", "with", "would",
    "you", "your", "yours", "im", "ive", "id", "dont", "doesnt", "didnt",
    "cant", "wont", "isnt", "arent", "thats", "heres", "theres", "please",
    "thanks", "thank", "hey", "hello", "hi", "rose", "okay", "ok", "yeah",
    "yes", "now", "today", "tomorrow", "yesterday",
}

_QUESTION_START = re.compile(
    r"^(?:what|who|where|when|why|how|which|whose|do|does|did|can|could|would|"
    r"will|shall|should|is|are|am|was|were|have|has|had|any)\b", re.I)
_PERSONAL_CUE = re.compile(
    r"\b(?:i|i'm|i've|i'd|i'll|me|my|mine|we|we're|our|ours|us)\b", re.I)
_EXPLICIT_CUE = re.compile(
    r"\b(?:remember|keep in mind|note that|save that|for future reference|"
    r"from now on|i prefer|i always|i never|i usually|i tend to)\b", re.I)
_REMINDER = re.compile(r"\b(?:remind me|set a (?:timer|reminder|alarm))\b", re.I)


# ---------------------------------------------------------------- text helpers
def _clean(text):
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value.strip(" \t\n\r")


def _norm(text):
    value = _clean(text).lower()
    value = re.sub(r"'s\b", "", value)
    value = re.sub(r"[^\w\s']", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _tokens(text):
    words = re.findall(r"[a-z0-9']+", _norm(text))
    out = set()
    for word in words:
        if word in _STOP or len(word) < 2:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.add(word)
    return out


def _jaccard(left, right):
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


_NEGATION = re.compile(
    r"\b(?:not|never|no|none|without|cannot|can't|don't|doesn't|didn't|"
    r"isn't|aren't|wasn't|weren't|won't|wouldn't|stopped|quit|gave up)\b", re.I)


def _negates(text):
    return bool(_NEGATION.search(_clean(text)))


# Facts that only describe the moment — today's to-do list, an empty inbox, a
# message just read — are not durable memory. Catch them before they reach the
# file, even if the extraction model slips.
_TRANSIENT = re.compile(
    r"\b(?:today|tonight|right\s+now|for\s+now|"
    r"this\s+(?:morning|afternoon|evening))\b"
    r"|\b(?:no|zero)\s+(?:unfinished|pending|open|unread|remaining)\b"
    r"|\b(?:doesn'?t|does\s+not|hasn'?t|has\s+not|have\s+no|has\s+no)\s+"
    r"(?:any\s+)?(?:unfinished|pending|open|unread|remaining)\b"
    r"|\b(?:saw|read|received|opened|checked)\s+"
    r"(?:a|an|the|his|her|their|my|our)?\s*"
    r"(?:linkedin\s+|email\s+|text\s+)?(?:message|email|notification|inbox)\b"
    r"|\b(?:asked|told)\s+(?:rose|me)\b"
    r"|\b(?:nothing|no\s+events?|no\s+meetings?)\s+(?:is\s+|are\s+)?on\s+"
    r"(?:the\s+|my\s+|his\s+|her\s+)?calendar\b",
    re.I,
)
_DATE_KEEP = re.compile(r"\b(?:birthday|birth|anniversary)\b", re.I)


def _transient(text):
    """True for passing status that must never become long-term memory."""
    value = _clean(text)
    if _DATE_KEEP.search(value):
        return False
    return bool(_TRANSIENT.search(value))


# When the model hands back "general", infer the most specific category from
# the wording. A confident non-general category from the model is left alone.
_CATEGORY_HINTS = (
    ("person", r"\b(?:name|sister|brother|mother|father|mom|mum|dad|wife|husband|"
               r"partner|girlfriend|boyfriend|son|daughter|child|children|family|"
               r"friend|colleague|boss|manager|roommate|cousin|uncle|aunt|"
               r"grandmother|grandfather|parents?)\b"),
    ("preference", r"\b(?:likes?|loves?|prefers?|preferred|enjoys?|favorites?|"
                   r"favourites?|dislikes?|hates?|avoids?|addressed\s+as|"
                   r"vegetarian|vegan)\b"),
    ("routine", r"\b(?:every\s+(?:day|morning|night|week|weekend)|wakes?\s+up|"
                r"bedtime|routine|usually|daily)\b"),
    ("work", r"\b(?:works?|working|job|office|company|employer|career|client|"
             r"deadline|meeting|project|business|freelanc\w*)\b"),
    ("health", r"\b(?:allerg\w*|doctor|medication|health|sleeps?|sleep|diet|"
               r"exercise|gym|illness|asthma|diabet\w*|therapy|therapist)\b"),
    ("finance", r"\b(?:budget|salary|income|rent|bank|money|spends?|savings?|"
                r"loan|bill|debt|invest\w*)\b"),
    ("place", r"\b(?:lives?|lived?|city|town|home|address|based\s+in|moved?\s+to)\b"),
    ("goal", r"\b(?:goal|wants?\s+to|plans?\s+to|aims?\s+to|hopes?\s+to|learning|"
             r"trying\s+to|intends?\s+to)\b"),
)


def _infer_category(text):
    value = _clean(text)
    for category, pattern in _CATEGORY_HINTS:
        if re.search(pattern, value, re.I):
            return category
    return "general"


def looks_secret(text):
    """True when a proposed fact looks like a credential or an ID number."""
    value = _clean(text)
    if _SECRET.search(value):
        return True
    if _EMAIL.search(value):
        return True
    if _LONG_NUMBER.search(value):
        return True
    return False


def looks_sensitive(text, category="general"):
    if category in _SENSITIVE_CATEGORIES:
        return True
    return bool(_SENSITIVE_WORDS.search(_clean(text)))


def _today():
    return date.today().isoformat()


def _days_since(stamp):
    try:
        then = datetime.strptime(stamp[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return 3650
    return max(0, (date.today() - then).days)


# ---------------------------------------------------------------- learning gate
def should_learn(text, reply=""):
    """Is this exchange worth a memory-extraction request?

    Deliberately conservative: questions, reminders, secrets and one-off commands
    are skipped. The model is the second filter, not the first.
    """
    value = _clean(text)
    if len(value.split()) < 3 or len(value) > 400:
        return False
    if looks_secret(value):
        return False
    if _transient(value):
        return False
    if _REMINDER.search(value):
        return False
    if value.endswith("?") and _QUESTION_START.match(value):
        return False
    if not (_PERSONAL_CUE.search(value) or _EXPLICIT_CUE.search(value)):
        return False
    # A question that isn't asking about the owner is usually not a fact.
    if value.endswith("?") and not _EXPLICIT_CUE.search(value):
        return False
    return True


def parse_facts(payload):
    """Validate the model's JSON into clean fact dicts.

    Accepts a JSON string, a dict like {"facts": [...]}, a bare list, or a single
    fact object. Bad items are dropped rather than raising, so one malformed
    entry never loses the rest.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if isinstance(payload, dict):
        if isinstance(payload.get("facts"), list):
            rows = payload["facts"]
        elif payload.get("text"):
            rows = [payload]
        else:
            rows = []
    elif isinstance(payload, list):
        rows = payload
    else:
        return []

    items = []
    for row in rows:
        if len(items) >= 3:
            break
        if isinstance(row, str):
            row = {"text": row}
        if not isinstance(row, dict):
            continue
        text = _clean(row.get("text") or row.get("fact") or "")
        if len(text) < 4 or len(text) > 240:
            continue
        if looks_secret(text):
            continue
        if _transient(text):
            continue
        category = str(row.get("category") or "general").strip().lower()
        if category not in CATEGORIES or category == "general":
            category = _infer_category(text)
        sensitive = row.get("sensitive")
        if not isinstance(sensitive, bool):
            sensitive = None
        items.append({
            "text": text,
            "category": category,
            "sensitive": sensitive,
            "replaces": _clean(row.get("replaces") or ""),
        })
    return items


def extraction_prompt(user_text, reply, existing=""):
    """The prompt Rose uses to decide what (if anything) is worth remembering."""
    return f"""You maintain the long-term memory of Rose, a personal assistant.

Read one exchange between Rose and her owner. Return 0 to 3 durable facts that
Rose should still know weeks from now.

Good facts are stable and about the owner: identity, relationships, names,
preferences, dislikes, routines, constraints, goals, ongoing projects, important
dates, and how they like to be helped. Write each as a short third-person
sentence about the owner, e.g. "Owner's sister is Anu" or "Owner prefers short
replies in the morning".

Do NOT return:
- questions, small talk, or one-off requests ("open Spotify", "what's the time")
- things that are only true right now (mood, weather, today's plan)
- today's status: empty task lists, unread counts, "nothing on the calendar",
  or whether something was finished today
- messages, emails or notifications the owner just saw or read
- facts about what Rose did or was asked to do in this exchange
- facts already covered by the existing memory below
- secrets: passwords, keys, card or account numbers, ID numbers, or email addresses
- anything you are not confident about

If new information contradicts an existing memory, put its exact text in
"replaces" and write the corrected fact in "text".

Set "sensitive" to true for health, money, identity documents, or private
conflict details. Set it false for ordinary preferences and people.

Existing memory:
{existing or "(empty)"}

Exchange:
Owner: {_clean(user_text)}
Rose: {_clean(reply)[:800]}

Return JSON only: {{"facts": [{{"text": "...", "category": "...", "sensitive": false, "replaces": ""}}]}}
Valid categories: {", ".join(sorted(CATEGORIES))}."""


# ---------------------------------------------------------------- the store
class Memory:
    """Facts about the owner, with merge, retrieval and privacy rules."""

    def __init__(self, path, settings_path=None):
        self.path = path
        self.settings_path = settings_path or os.path.splitext(path)[0] + ".settings.json"
        self._lock = threading.RLock()
        self._facts = []
        self._settings = {"auto": True}
        self._load()
        self._load_settings()

    # -- persistence
    def _load(self):
        raw = None
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except Exception:
            raw = None
        if not isinstance(raw, list):
            self._facts = []
            return

        changed = False
        facts = []
        seen = set()
        for row in raw:
            if isinstance(row, str):
                row = {"fact": row}
                changed = True
            if not isinstance(row, dict):
                continue
            text = _clean(row.get("fact") or row.get("text") or "")
            if not text:
                continue
            key = _norm(text)
            if key in seen:
                changed = True
                continue
            seen.add(key)
            added = str(row.get("added") or _today())[:10]
            fact = {
                "id": str(row.get("id") or uuid.uuid4().hex[:10]),
                "fact": text,
                "category": str(row.get("category") or "general").lower(),
                "added": added,
                "updated": str(row.get("updated") or added)[:10],
                "source": str(row.get("source") or "manual"),
                "pinned": bool(row.get("pinned")),
                "sensitive": bool(row.get("sensitive")),
            }
            if fact["category"] not in CATEGORIES:
                fact["category"] = "general"
            if not row.get("id") or row.get("updated") is None:
                changed = True
            facts.append(fact)
        self._facts = facts
        if changed:
            self._save()

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self._facts, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _load_settings(self):
        try:
            with open(self.settings_path, encoding="utf-8") as handle:
                saved = json.load(handle)
        except Exception:
            return
        if not isinstance(saved, dict):
            return
        if isinstance(saved.get("auto"), bool):
            self._settings["auto"] = saved["auto"]
        if isinstance(saved.get("capture_day"), str):
            self._settings["capture_day"] = saved["capture_day"]
        if isinstance(saved.get("captures"), int):
            self._settings["captures"] = max(0, saved["captures"])

    def _save_settings(self):
        tmp = self.settings_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self._settings, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, self.settings_path)

    @property
    def auto_enabled(self):
        with self._lock:
            return bool(self._settings["auto"])

    @auto_enabled.setter
    def auto_enabled(self, enabled):
        with self._lock:
            self._settings["auto"] = bool(enabled)
            self._save_settings()

    def _roll_captures(self):
        today = _today()
        if self._settings.get("capture_day") != today:
            self._settings["capture_day"] = today
            self._settings["captures"] = 0

    def capture_budget(self, limit=None):
        """Is there room left in today's automatic-learning budget?"""
        limit = CAPTURE_LIMIT if limit is None else limit
        with self._lock:
            self._roll_captures()
            return int(self._settings.get("captures") or 0) < limit

    def record_capture(self):
        with self._lock:
            self._roll_captures()
            self._settings["captures"] = int(self._settings.get("captures") or 0) + 1
            self._save_settings()

    # -- reading
    def all(self):
        with self._lock:
            return [dict(fact) for fact in self._facts]

    def count(self):
        with self._lock:
            return len(self._facts)

    def get(self, fact_id):
        with self._lock:
            for fact in self._facts:
                if fact["id"] == fact_id:
                    return dict(fact)
        return None

    def bullets(self):
        """Every fact, for the explicit "what do you remember" tool."""
        with self._lock:
            return [fact["fact"] for fact in self._facts]

    def search(self, query, limit=8):
        tokens = _tokens(query)
        with self._lock:
            facts = list(self._facts)
        ranked = []
        for fact in facts:
            score = self._score(fact, tokens)
            if score > 0:
                ranked.append((score, fact))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        return [dict(fact) for _, fact in ranked[:limit]]

    def prompt_block(self, query="", limit=None, include_sensitive=True):
        """The bullet list injected into the system prompt for one message."""
        limit = limit or DEFAULT_PROMPT_LIMIT
        tokens = _tokens(query)
        with self._lock:
            pool = [fact for fact in self._facts
                    if include_sensitive or not fact["sensitive"]]
        if not pool:
            return ""

        pinned = [fact for fact in pool if fact["pinned"]]
        scored = sorted(((self._score(fact, tokens), fact) for fact in pool),
                        key=lambda pair: pair[0], reverse=True)
        recent = sorted(pool, key=lambda fact: fact["updated"], reverse=True)

        chosen, seen = [], set()
        for fact in pinned + [fact for _, fact in scored] + recent:
            if fact["id"] in seen:
                continue
            seen.add(fact["id"])
            chosen.append(fact)
            if len(chosen) >= limit:
                break
        return "\n".join(f"- {fact['fact']}" for fact in chosen)

    @staticmethod
    def _score(fact, query_tokens):
        if fact["pinned"]:
            return 100.0
        fact_tokens = _tokens(fact["fact"])
        if not fact_tokens:
            return 0.0
        overlap = len(fact_tokens & query_tokens) if query_tokens else 0
        score = overlap / math.sqrt(len(fact_tokens))
        if _days_since(fact["updated"]) <= 14:
            score += 0.15
        return score

    def search_history(self, history, query, limit=6, skip_last=0):
        """Find earlier conversation turns that match a query."""
        tokens = _tokens(query)
        if not tokens:
            return []
        rows = list(history)
        if skip_last:
            rows = rows[:-skip_last]
        hits = []
        for row in rows:
            text = _clean(row.get("text", ""))
            if not text:
                continue
            row_tokens = _tokens(text)
            if not row_tokens:
                continue
            overlap = len(row_tokens & tokens)
            if not overlap:
                continue
            score = overlap / math.sqrt(len(row_tokens))
            # What the owner said is the part worth remembering; Rose's replies
            # are mostly questions and acknowledgements.
            if row.get("role") == "user":
                score += 0.25
            hits.append({
                "role": "you" if row.get("role") == "user" else "Rose",
                "text": text,
                "ts": row.get("ts"),
                "score": score,
            })
        hits.sort(key=lambda hit: hit["score"], reverse=True)
        return hits[:limit]

    # -- writing
    def add(self, text, category="general", source="auto", sensitive=None,
            replaces=""):
        """Save a fact, merging or superseding an existing one when appropriate.

        Returns {"action": ..., "fact": ..., "reason": ...} where action is one of
        added, merged, replaced, duplicate, or rejected.
        """
        text = _clean(text)
        if len(text) < 4:
            return {"action": "rejected", "reason": "That fact is too short.", "fact": None}
        if len(text) > 240:
            text = text[:240].rstrip()
        if looks_secret(text):
            return {"action": "rejected", "reason": "I don't save passwords, keys or ID numbers.",
                    "fact": None}
        if _transient(text):
            return {"action": "rejected",
                    "reason": "I only keep lasting things, not passing status.", "fact": None}
        if category not in CATEGORIES:
            category = "general"
        if category == "general":
            category = _infer_category(text)
        if sensitive is None:
            sensitive = looks_sensitive(text, category)
        sensitive = bool(sensitive)
        source = "manual" if source == "manual" else "auto"
        today = _today()
        new_tokens = _tokens(text)

        with self._lock:
            target = self._resolve(replaces, new_tokens)
            if target is not None:
                return self._supersede(target, text, category, source, sensitive, today)

            for fact in self._facts:
                # "Owner eats meat" and "Owner does not eat meat" look almost
                # identical to a token comparison, so never merge across a
                # negation. A contradiction must go through `replaces`.
                if _negates(fact["fact"]) != _negates(text):
                    continue
                if _jaccard(_tokens(fact["fact"]), new_tokens) >= 0.72:
                    # A manual correction always wins. Automatic capture never
                    # overwrites something the owner wrote down on purpose.
                    if fact["source"] == "manual" and source == "auto":
                        return {"action": "duplicate", "fact": dict(fact),
                                "reason": "Already remembered."}
                    return self._supersede(fact, text, category, source, sensitive, today)

            fact = {
                "id": uuid.uuid4().hex[:10],
                "fact": text,
                "category": category,
                "added": today,
                "updated": today,
                "source": source,
                "pinned": False,
                "sensitive": sensitive,
            }
            self._facts.append(fact)
            self._trim()
            self._save()
            return {"action": "added", "fact": dict(fact), "reason": ""}

    def _resolve(self, replaces, new_tokens):
        needle = _clean(replaces)
        if not needle:
            return None
        for fact in self._facts:
            if fact["id"] == needle:
                return fact
        target_tokens = _tokens(needle)
        best, best_score = None, 0.0
        for fact in self._facts:
            score = _jaccard(_tokens(fact["fact"]), target_tokens)
            if score > best_score:
                best, best_score = fact, score
        return best if best_score >= 0.5 else None

    def _supersede(self, fact, text, category, source, sensitive, today):
        if _norm(fact["fact"]) == _norm(text):
            return {"action": "duplicate", "fact": dict(fact), "reason": ""}
        action = "replaced" if source == "manual" else "merged"
        fact["fact"] = text
        fact["updated"] = today
        if category != "general" or fact["category"] == "general":
            fact["category"] = category
        if source == "manual":
            fact["source"] = "manual"
        fact["sensitive"] = bool(fact["sensitive"] or sensitive)
        self._save()
        return {"action": action, "fact": dict(fact), "reason": ""}

    def _trim(self):
        if len(self._facts) <= MAX_FACTS:
            return
        pinned = [fact for fact in self._facts if fact["pinned"]]
        rest = [fact for fact in self._facts if not fact["pinned"]]
        rest.sort(key=lambda fact: fact["updated"])
        keep = pinned + rest[-(MAX_FACTS - len(pinned)):] if len(pinned) < MAX_FACTS else pinned[-MAX_FACTS:]
        order = {fact["id"]: index for index, fact in enumerate(self._facts)}
        self._facts[:] = sorted(keep, key=lambda fact: order[fact["id"]])

    def tidy(self):
        """Remove passing status and re-tag generic facts.

        Pinned facts are never removed. Returns the removed rows and how many
        categories were corrected.
        """
        removed, retagged = [], 0
        with self._lock:
            keep = []
            for fact in self._facts:
                if not fact.get("pinned") and _transient(fact["fact"]):
                    removed.append(dict(fact))
                    continue
                if fact.get("category") == "general":
                    better = _infer_category(fact["fact"])
                    if better != "general":
                        fact["category"] = better
                        if better in _SENSITIVE_CATEGORIES:
                            fact["sensitive"] = True
                        retagged += 1
                keep.append(fact)
            if removed or retagged:
                self._facts[:] = keep
                self._save()
        return {"removed": removed, "retagged": retagged}

    def delete(self, fact_id):
        fact_id = str(fact_id or "")
        if not fact_id:
            return False
        with self._lock:
            before = len(self._facts)
            self._facts[:] = [fact for fact in self._facts if fact["id"] != fact_id]
            changed = len(self._facts) != before
            if changed:
                self._save()
            return changed

    def set_pinned(self, fact_id, pinned):
        with self._lock:
            for fact in self._facts:
                if fact["id"] == str(fact_id or ""):
                    fact["pinned"] = bool(pinned)
                    self._save()
                    return True
        return False

    def forget(self, keyword):
        needle = _clean(keyword).lower()
        if not needle:
            return 0
        with self._lock:
            keep = [fact for fact in self._facts if needle not in fact["fact"].lower()]
            removed = len(self._facts) - len(keep)
            if removed:
                self._facts[:] = keep
                self._save()
            return removed

    def forget_all(self):
        with self._lock:
            removed = len(self._facts)
            self._facts.clear()
            self._save()
            return removed
